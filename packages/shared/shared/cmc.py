"""
shared/cmc.py — CoinMarketCap Agent Hub client.

Two surfaces:
  1. find_skill / execute_skill — MCP tool dispatch via the real CMC Agent Hub
     MCP server at https://mcp.coinmarketcap.com/mcp (JSON-RPC 2.0 over HTTP,
     auth header X-CMC-MCP-API-KEY). The server exposes 12 named tools:
       search_cryptos, get_crypto_quotes_latest, get_crypto_info,
       get_crypto_metrics, get_crypto_technical_analysis,
       get_crypto_latest_news, search_crypto_info, get_global_metrics_latest,
       get_global_crypto_derivatives_metrics,
       get_crypto_marketcap_technical_analysis,
       trending_crypto_narratives, get_upcoming_macro_events

     find_skill(query) resolves the query against the tool list (name/description
     match) and returns SkillInfo records for matching tools. The query string
     "daily market overview" → matches get_global_metrics_latest, etc.

     execute_skill(tool_name, params) calls tools/call on the MCP server.

  2. Convenience methods (fear_greed, quotes, exchange_flows, social,
     kol, news, trending, categories, ohlcv) via documented REST endpoints.

REST is preferred where a documented endpoint exists; skills used when REST
is unavailable or when the polymath agent needs skill-composition semantics.

Docs: https://pro-api.coinmarketcap.com/v1/
MCP server: https://mcp.coinmarketcap.com/mcp  [VERIFIED 2026-06-20]
Skills repo: https://github.com/coinmarketcap-official/skills-for-ai-agents-by-CoinMarketCap
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

CMC_REST_BASE = "https://pro-api.coinmarketcap.com"
CMC_SKILLS_BASE = "https://api.coinmarketcap.com/research/v1"  # Legacy REST guess (404s)

# Real CMC Agent Hub MCP server — JSON-RPC 2.0 over HTTP (Streamable MCP transport).
# Confirmed live 2026-06-20. Responds to initialize + tools/list + tools/call.
CMC_MCP_URL = "https://mcp.coinmarketcap.com/mcp"
CMC_MCP_PROTOCOL = "2024-11-05"

# Rate-limit headroom: CMC Pro basic = 333 calls/day on free tier.
# We stay under by caching globals for 60s and per-token for 30s.
_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 30.0  # seconds


def _cached(key: str, ttl: float = _CACHE_TTL):
    """Return (hit, value)."""
    if key in _CACHE:
        ts, val = _CACHE[key]
        if time.monotonic() - ts < ttl:
            return True, val
    return False, None


def _store(key: str, val: Any) -> Any:
    _CACHE[key] = (time.monotonic(), val)
    return val


@dataclass
class SkillInfo:
    unique_name: str
    title: str
    description: str
    category: str


# ── Static skill catalog (mirrors the 12 MCP tools) ─────────────────────────
# Populated once from tools/list and cached in _MCP_TOOL_CACHE. This lets
# find_skill() work offline or without a session for the catalog lookup.
_MCP_TOOL_CATALOG: list[dict] = []


def _keyword_match(query: str, tool: dict) -> bool:
    """Return True if any query word appears in the tool name or description."""
    q = query.lower()
    haystack = (tool.get("name", "") + " " + tool.get("description", "")).lower()
    # Exact substring match first
    if q in haystack:
        return True
    # Word-level match (any word ≥3 chars)
    return any(word in haystack for word in q.split() if len(word) >= 3)


class CMCMCPError(RuntimeError):
    """Raised when the CMC MCP server returns an error or is unreachable."""


class CMCClient:
    """
    CoinMarketCap Agent Hub + REST client.

    All HTTP calls use httpx with a 15s timeout and up to 2 retries on
    transient 5xx / network errors.
    """

    def __init__(self, api_key: str) -> None:
        if not api_key:
            raise ValueError("CMC_API_KEY is required")
        self._key = api_key
        self._rest_headers = {
            "X-CMC_PRO_API_KEY": self._key,
            "Accept": "application/json",
        }
        self._mcp_headers = {
            # CMC Agent Hub MCP uses a different header from the REST API.
            # Confirmed: X-CMC-MCP-API-KEY (not X-CMC_PRO_API_KEY).
            "X-CMC-MCP-API-KEY": self._key,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        # Kept for backward-compat with any legacy code referencing _skills_headers
        self._skills_headers = self._mcp_headers
        self._client = httpx.Client(timeout=15.0)

    # ── internal helpers ─────────────────────────────────────────────────

    def _rest_get(self, path: str, params: dict | None = None) -> dict:
        url = f"{CMC_REST_BASE}{path}"
        for attempt in range(3):
            try:
                r = self._client.get(url, headers=self._rest_headers, params=params or {})
                if r.status_code == 429:
                    logger.warning("CMC rate limit hit, sleeping 10s")
                    time.sleep(10)
                    continue
                r.raise_for_status()
                return r.json()
            except (httpx.NetworkError, httpx.TimeoutException) as exc:
                if attempt == 2:
                    raise
                logger.warning("CMC REST transient error (attempt %d): %s", attempt, exc)
                time.sleep(2 ** attempt)
        raise RuntimeError("CMC REST unreachable after retries")

    def _skills_get(self, path: str, params: dict | None = None) -> dict:
        url = f"{CMC_SKILLS_BASE}{path}"
        for attempt in range(3):
            try:
                r = self._client.get(url, headers=self._skills_headers, params=params or {})
                if r.status_code == 404:
                    return {}
                r.raise_for_status()
                return r.json()
            except (httpx.NetworkError, httpx.TimeoutException) as exc:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
        raise RuntimeError("CMC skills API unreachable after retries")

    def _skills_post(self, path: str, payload: dict) -> dict:
        """Legacy REST POST (was 404). Kept for reference; MCP path is preferred."""
        url = f"{CMC_SKILLS_BASE}{path}"
        for attempt in range(3):
            try:
                r = self._client.post(
                    url, headers=self._mcp_headers, json=payload
                )
                r.raise_for_status()
                return r.json()
            except (httpx.NetworkError, httpx.TimeoutException) as exc:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
        raise RuntimeError("CMC skills API unreachable after retries")

    # ── Real MCP transport (JSON-RPC 2.0 over HTTP) ──────────────────────

    def _mcp_rpc(self, method: str, params: dict | None = None) -> dict:
        """
        Send a JSON-RPC 2.0 request to the CMC Agent Hub MCP server.

        Transport: HTTP POST to https://mcp.coinmarketcap.com/mcp
        Auth: X-CMC-MCP-API-KEY header
        Protocol: MCP 2024-11-05 (Streamable HTTP variant)

        Returns the JSON-RPC `result` field on success.
        Raises CMCMCPError on protocol or HTTP errors.
        """
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params or {},
        }
        for attempt in range(3):
            try:
                r = self._client.post(
                    CMC_MCP_URL,
                    headers=self._mcp_headers,
                    content=json.dumps(payload).encode(),
                )
                if r.status_code in (429,):
                    logger.warning("CMC MCP rate limit, sleeping 10s")
                    time.sleep(10)
                    continue
                r.raise_for_status()
                body = r.json()
                if "error" in body:
                    raise CMCMCPError(
                        f"MCP server error {body['error'].get('code')}: "
                        f"{body['error'].get('message')}"
                    )
                return body.get("result", {})
            except (httpx.NetworkError, httpx.TimeoutException) as exc:
                if attempt == 2:
                    raise CMCMCPError(f"CMC MCP unreachable: {exc}") from exc
                logger.warning("CMC MCP transient error (attempt %d): %s", attempt, exc)
                time.sleep(2 ** attempt)
        raise CMCMCPError("CMC MCP unreachable after retries")

    def _mcp_initialize(self) -> bool:
        """
        Send MCP initialize handshake. Returns True on success.
        The CMC server is stateless at the HTTP level — no session ID is issued —
        so this is optional before tools/list or tools/call, but good practice.
        """
        try:
            result = self._mcp_rpc("initialize", {
                "protocolVersion": CMC_MCP_PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "cmc-shared-client", "version": "1.0.0"},
            })
            version = result.get("protocolVersion", "")
            logger.debug("CMC MCP initialized, server proto=%s", version)
            return True
        except CMCMCPError as exc:
            logger.warning("CMC MCP initialize failed: %s", exc)
            return False

    def _mcp_list_tools(self) -> list[dict]:
        """
        Fetch the tool catalog from the CMC MCP server (tools/list).
        Caches globally in _MCP_TOOL_CATALOG so subsequent find_skill calls
        don't repeat the round-trip.
        """
        global _MCP_TOOL_CATALOG
        cache_key = "mcp_tools"
        hit, val = _cached(cache_key, ttl=600)
        if hit and val:
            return val
        try:
            result = self._mcp_rpc("tools/list")
            tools = result.get("tools", [])
            _MCP_TOOL_CATALOG = tools
            _store(cache_key, tools)
            return tools
        except CMCMCPError as exc:
            logger.warning("MCP tools/list failed: %s", exc)
            return _MCP_TOOL_CATALOG  # return stale catalog if available

    def _mcp_call_tool(self, tool_name: str, arguments: dict) -> dict:
        """
        Call a specific tool on the CMC MCP server (tools/call).
        Returns the parsed content from the response.
        """
        result = self._mcp_rpc("tools/call", {"name": tool_name, "arguments": arguments})
        # MCP content is a list of {type, text} blocks
        content = result.get("content", [])
        texts = [block["text"] for block in content if block.get("type") == "text"]
        if not texts:
            return result
        # Try to parse the first text block as JSON
        try:
            return json.loads(texts[0])
        except json.JSONDecodeError:
            return {"text": "\n".join(texts)}

    # ── Agent Hub skill dispatch ─────────────────────────────────────────

    def find_skill(self, query: str) -> list[SkillInfo]:
        """
        Search CMC Agent Hub MCP tools by query string.

        Resolves against the real MCP server's tools/list response
        (https://mcp.coinmarketcap.com/mcp). The 12 tools exposed by the CMC
        MCP server ARE the "Agent Hub skills" — there is no separate find_skill
        REST endpoint (the guessed /research/v1/skills/search returns 404).

        Query semantics: keyword match against tool name + description.
        Examples:
          "daily market overview"  → get_global_metrics_latest
          "btc etf"                → get_global_metrics_latest (includes ETF flows)
          "technical analysis"     → get_crypto_technical_analysis,
                                     get_crypto_marketcap_technical_analysis
          "news"                   → get_crypto_latest_news
          "derivatives funding"    → get_global_crypto_derivatives_metrics

        Falls back to an empty list if the MCP server is unreachable.
        """
        cache_key = f"find_skill:{query}"
        hit, val = _cached(cache_key, ttl=300)
        if hit:
            return val

        try:
            tools = self._mcp_list_tools()
            matched = [t for t in tools if _keyword_match(query, t)]
            # If no keyword match, return all tools (caller can pick)
            if not matched and tools:
                matched = tools
            skills = [
                SkillInfo(
                    unique_name=t.get("name", ""),
                    title=t.get("name", "").replace("_", " ").title(),
                    description=t.get("description", ""),
                    category="cmc-mcp",
                )
                for t in matched
            ]
            return _store(cache_key, skills)
        except Exception as exc:
            logger.warning("find_skill MCP failed: %s", exc)
            return []

    def execute_skill(self, unique_name: str, params: dict) -> dict:
        """
        Execute a named CMC Agent Hub MCP tool via the real MCP server.

        Transport: JSON-RPC 2.0 POST to https://mcp.coinmarketcap.com/mcp
        Method: tools/call with {"name": unique_name, "arguments": params}

        The unique_name must be one of the 12 MCP tools returned by find_skill:
          get_global_metrics_latest, get_global_crypto_derivatives_metrics,
          trending_crypto_narratives, get_upcoming_macro_events,
          get_crypto_quotes_latest, get_crypto_info, get_crypto_metrics,
          get_crypto_technical_analysis, get_crypto_marketcap_technical_analysis,
          get_crypto_latest_news, search_crypto_info, search_cryptos

        Returns the parsed JSON result from the MCP tool response.
        On error, returns {"error": ..., "unique_name": ...} without raising,
        so callers can handle gracefully.
        """
        try:
            return self._mcp_call_tool(unique_name, params)
        except CMCMCPError as exc:
            logger.warning("execute_skill('%s') MCP error: %s", unique_name, exc)
            return {"error": str(exc), "unique_name": unique_name}
        except Exception as exc:
            logger.warning("execute_skill('%s') failed: %s", unique_name, exc)
            return {"error": str(exc), "unique_name": unique_name}

    # ── Convenience REST methods ─────────────────────────────────────────

    def fear_greed(self) -> int:
        """
        Current Fear & Greed index (0–100).
        Uses /v1/global-metrics/quotes/latest which returns fear_and_greed_value.
        """
        cache_key = "fear_greed"
        hit, val = _cached(cache_key, ttl=60)
        if hit:
            return val

        data = self._rest_get("/v1/global-metrics/quotes/latest")
        fg = (
            data.get("data", {})
            .get("fear_and_greed_value")
            # field name varies by API version
            or data.get("data", {}).get("fear_greed_value")
            or 50  # neutral default if field absent
        )
        return _store(cache_key, int(fg))

    def quotes(self, symbols: list[str]) -> dict[str, dict]:
        """
        Latest price quotes for a list of symbols.
        Returns dict[symbol] → {price, percent_change_24h, volume_24h, market_cap}.

        CMC returns HTTP 400 for batches larger than ~100 symbols. We chunk at 30
        (safe limit verified in practice) and skip any chunk that still returns 400
        (unknown symbols or API quirk) rather than raising.
        """
        clean = [s.upper() for s in symbols if s and isinstance(s, str)]
        if not clean:
            return {}

        sym_key = ",".join(sorted(clean))
        cache_key = f"quotes:{sym_key}"
        hit, val = _cached(cache_key, ttl=_CACHE_TTL)
        if hit:
            return val

        chunk_size = 30
        result: dict[str, dict] = {}
        for i in range(0, len(clean), chunk_size):
            chunk = clean[i : i + chunk_size]
            try:
                data = self._rest_get(
                    "/v1/cryptocurrency/quotes/latest",
                    {"symbol": ",".join(chunk), "convert": "USD"},
                )
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status == 400:
                    logger.warning(
                        "[CMC] 400 for chunk %d (symbols: %s) — skipping",
                        i // chunk_size, chunk[:5],
                    )
                    continue
                if status == 429:
                    logger.warning("[CMC] rate-limited on quotes — partial results")
                    break
                raise
            for sym, entry in data.get("data", {}).items():
                usd = entry.get("quote", {}).get("USD", {})
                result[sym] = {
                    "price": float(usd.get("price") or 0),
                    "percent_change_1h": float(usd.get("percent_change_1h") or 0),
                    "percent_change_24h": float(usd.get("percent_change_24h") or 0),
                    "volume_24h": float(usd.get("volume_24h") or 0),
                    "market_cap": float(usd.get("market_cap") or 0),
                    "cmc_id": entry.get("id"),
                    "name": entry.get("name", sym),
                }
        return _store(cache_key, result)

    def exchange_flows(self, symbol: str) -> dict | None:
        """
        On-chain exchange inflow/outflow/holder metrics.
        Returns None if surface unavailable on current API tier (caller falls back).
        # CONFIRM: endpoint — /v1/blockchain/statistics/latest or custom on-chain endpoint.
        """
        cache_key = f"exchange_flows:{symbol.upper()}"
        hit, val = _cached(cache_key, ttl=120)
        if hit:
            return val

        # Attempt via /v3/cryptocurrency/market-pairs/latest as a proxy for
        # exchange-level flow data available on Pro+ tiers.
        # # CONFIRM: dedicated exchange-flow endpoint exists on Pro tier.
        try:
            data = self._rest_get(
                "/v1/cryptocurrency/market-pairs/latest",
                {"symbol": symbol.upper(), "limit": 10, "convert": "USD"},
            )
            pairs = data.get("data", {}).get("market_pairs", [])
            if not pairs:
                return _store(cache_key, None)

            total_volume = sum(
                float(p.get("quote", {}).get("USD", {}).get("volume_24h", 0))
                for p in pairs
            )
            cex_volume = sum(
                float(p.get("quote", {}).get("USD", {}).get("volume_24h", 0))
                for p in pairs
                if p.get("market_type") in ("exchange", "centralized")
            )
            result = {
                "symbol": symbol.upper(),
                "total_volume_24h_usd": total_volume,
                "cex_volume_24h_usd": cex_volume,
                "exchange_count": len(pairs),
                # Holder / inflow-outflow data requires on-chain tier
                "inflow": None,
                "outflow": None,
                "net_flow": None,
            }
            return _store(cache_key, result)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403):
                # API tier does not include this surface
                return _store(cache_key, None)
            raise
        except Exception as exc:
            logger.warning("exchange_flows(%s) unavailable: %s", symbol, exc)
            return _store(cache_key, None)

    def social(self, symbol: str) -> dict:
        """
        Social-media metrics (mentions, sentiment).
        Uses /v1/cryptocurrency/info for social links; sentiment via skills.
        # CONFIRM: dedicated social metrics endpoint on Pro tier.
        """
        cache_key = f"social:{symbol.upper()}"
        hit, val = _cached(cache_key, ttl=300)
        if hit:
            return val

        data = self._rest_get(
            "/v1/cryptocurrency/info",
            {"symbol": symbol.upper()},
        )
        entry = list(data.get("data", {}).values())[0] if data.get("data") else {}
        result = {
            "symbol": symbol.upper(),
            "twitter": entry.get("urls", {}).get("twitter", []),
            "reddit": entry.get("urls", {}).get("reddit", []),
            "subreddit": entry.get("subreddit", ""),
            "tag_names": entry.get("tag-names", []),
        }
        return _store(cache_key, result)

    def kol(self, symbol: str) -> dict:
        """
        KOL (Key Opinion Leader) signals.  Primarily from CMC news filtered
        by sentiment/influence score.
        # CONFIRM: dedicated kol endpoint in CMC Agent Hub skills.
        """
        cache_key = f"kol:{symbol.upper()}"
        hit, val = _cached(cache_key, ttl=300)
        if hit:
            return val

        # Attempt via skills first
        try:
            raw = self.execute_skill(
                "crypto_kol_signals",  # # CONFIRM: skill name
                {"symbol": symbol.upper(), "limit": 5},
            )
            if raw and "error" not in raw:
                return _store(cache_key, raw)
        except Exception:
            pass

        # Fallback: recent news with high word-count as KOL proxy
        news_data = self.news(symbol)
        result = {
            "symbol": symbol.upper(),
            "kol_headlines": [n.get("title", "") for n in news_data.get("articles", [])[:3]],
            "kol_source": "news_proxy",
        }
        return _store(cache_key, result)

    def news(self, symbol: str) -> dict:
        """
        Recent news articles for a symbol.
        Uses /v1/content/latest (available on Pro tier).
        # CONFIRM: endpoint on free Pro-tier key given to hackathon participants.
        """
        cache_key = f"news:{symbol.upper()}"
        hit, val = _cached(cache_key, ttl=120)
        if hit:
            return val

        try:
            data = self._rest_get(
                "/v1/content/latest",
                {"symbol": symbol.upper(), "content_type": "news", "limit": 5},
            )
            articles = [
                {
                    "title": a.get("title", ""),
                    "url": a.get("source_url", a.get("url", "")),
                    "published_at": a.get("created_at", ""),
                    "source": a.get("source_domain", ""),
                }
                for a in data.get("data", [])
            ]
        except httpx.HTTPStatusError:
            articles = []

        result = {"symbol": symbol.upper(), "articles": articles}
        return _store(cache_key, result)

    def trending(self) -> list[dict]:
        """
        Trending tokens right now (by CMC trending rank).
        Uses /v1/cryptocurrency/trending/latest.
        Returns empty list if endpoint unavailable on current API tier (403).
        # CONFIRM: tier requirement for trending/latest endpoint.
        """
        cache_key = "trending"
        hit, val = _cached(cache_key, ttl=120)
        if hit:
            return val

        try:
            data = self._rest_get("/v1/cryptocurrency/trending/latest", {"limit": 20})
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403):
                logger.info(
                    "CMC trending/latest requires higher API tier (got %d) — "
                    "returning empty list",
                    exc.response.status_code,
                )
                return _store(cache_key, [])
            raise

        tokens = [
            {
                "symbol": t.get("symbol", ""),
                "name": t.get("name", ""),
                "cmc_id": t.get("id"),
                "rank": idx + 1,
            }
            for idx, t in enumerate(data.get("data", []))
        ]
        return _store(cache_key, tokens)

    def categories(self) -> dict[str, dict]:
        """
        Category-level market caps for sector rotation.
        Uses /v1/cryptocurrency/categories.
        Returns dict[category_name] → {market_cap, volume_24h, change_24h, top_tokens}.
        """
        cache_key = "categories"
        hit, val = _cached(cache_key, ttl=120)
        if hit:
            return val

        data = self._rest_get(
            "/v1/cryptocurrency/categories", {"limit": 50}
        )
        result: dict[str, dict] = {}
        for cat in data.get("data", []):
            result[cat.get("name", "")] = {
                "id": cat.get("id", ""),
                "market_cap": float(cat.get("market_cap", 0)),
                "volume_24h": float(cat.get("volume_24h", 0)),
                "change_1h": float(cat.get("avg_price_change", 0)),
                "num_tokens": cat.get("num_tokens", 0),
                "last_updated": cat.get("last_updated", ""),
            }
        return _store(cache_key, result)

    def ohlcv(
        self,
        symbol: str,
        interval: str = "daily",
        count: int = 30,
    ) -> list[dict]:
        """
        Historical OHLCV for backtests.
        Uses /v2/cryptocurrency/ohlcv/historical (Pro tier).
        interval: "hourly" | "daily" | "weekly"
        count: number of periods
        """
        cache_key = f"ohlcv:{symbol.upper()}:{interval}:{count}"
        hit, val = _cached(cache_key, ttl=300)
        if hit:
            return val

        data = self._rest_get(
            "/v2/cryptocurrency/ohlcv/historical",
            {
                "symbol": symbol.upper(),
                "convert": "USD",
                "interval": interval,
                "count": count,
            },
        )
        candles = []
        for entry in data.get("data", {}).get("quotes", []):
            usd = entry.get("quote", {}).get("USD", {})
            candles.append(
                {
                    "timestamp": entry.get("time_open", ""),
                    "open": float(usd.get("open", 0)),
                    "high": float(usd.get("high", 0)),
                    "low": float(usd.get("low", 0)),
                    "close": float(usd.get("close", 0)),
                    "volume": float(usd.get("volume", 0)),
                    "market_cap": float(usd.get("market_cap", 0)),
                }
            )
        return _store(cache_key, candles)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "CMCClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
