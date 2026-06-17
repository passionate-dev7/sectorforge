"""
sectorforge/data/cmc_fetcher.py

CoinMarketCap REST + MCP API data layer for SectorForge.

Surface verification status:
  /v1/cryptocurrency/categories  — CMC REST, confirmed (returns category list with
                                   num_tokens, market_cap, volume_24h, percent_change_*)
  /v1/cryptocurrency/category    — CMC REST, confirmed (returns tokens in a category)
  trending_crypto_narratives     — CMC MCP tool, confirmed live (cmc-agent-hub-execute-endpoint.md)
  get_global_metrics_latest      — CMC MCP tool, confirmed live
  get_crypto_quotes_latest       — CMC MCP tool, confirmed live

  CMC OHLCV historical           — # CONFIRM: 403 on free/basic tier. SectorForge uses
                                   CoinGecko free daily OHLCV as documented fallback
                                   (same pattern as CrossFlow / PulseLead).

CoinGecko free tier:
  /coins/{id}/market_chart       — daily OHLCV for any coin, no key needed (rate-limited)
  /search                        — symbol → coingecko id mapping
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

CMC_REST_BASE = "https://pro-api.coinmarketcap.com"
CMC_MCP_BASE  = "https://mcp.coinmarketcap.com/mcp"
CG_BASE       = "https://api.coingecko.com/api/v3"

CACHE_DIR = Path(__file__).parent.parent.parent / "data" / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

_RATE_DELAY = 0.3   # seconds between CMC REST calls
_CG_DELAY   = 1.5   # CoinGecko rate limit is tighter on free tier


# ── Auth helpers ─────────────────────────────────────────────────────────────

def _api_key() -> str:
    key = os.environ.get("CMC_API_KEY", "")
    if not key:
        raise RuntimeError(
            "CMC_API_KEY not set. Add it to build/.env or export CMC_API_KEY=<your key>."
        )
    return key


def _rest_headers() -> dict:
    return {"X-CMC_PRO_API_KEY": _api_key(), "Accept": "application/json"}


def _mcp_headers() -> dict:
    return {"X-CMC-MCP-API-KEY": _api_key(), "Accept": "application/json"}


def _mcp_call(tool_name: str, arguments: dict) -> dict:
    """
    Call a CMC MCP tool via JSON-RPC 2.0.
    Returns parsed dict from the MCP content block.
    """
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }
    resp = httpx.post(CMC_MCP_BASE, json=payload, headers=_mcp_headers(), timeout=30)
    resp.raise_for_status()
    result = resp.json()
    content = result.get("result", {}).get("content", [])
    if content and isinstance(content, list):
        text = content[0].get("text", "{}")
        return json.loads(text)
    return {}


# ── CMC REST: categories ──────────────────────────────────────────────────────

def get_categories(limit: int = 100) -> list[dict]:
    """
    Fetch CMC category list with market-cap metrics.

    Endpoint: GET /v1/cryptocurrency/categories
    Returns: list of category dicts, each with:
      {id, name, num_tokens, avg_price_change, market_cap, market_cap_change,
       volume_24h, percent_change_1h / _24h / _7d / _30d / _60d / _90d}

    # CONFIRM: percent_change_* fields represent category market-cap % change
    over those windows, NOT token-level price change. This is the primary
    input for SectorForge's ROC factor.
    """
    cache_file = CACHE_DIR / "categories.json"
    # Cache categories for 15 minutes (they update every few hours on CMC)
    if cache_file.exists():
        age_min = (time.time() - cache_file.stat().st_mtime) / 60
        if age_min < 15:
            with open(cache_file) as f:
                return json.load(f)

    resp = httpx.get(
        f"{CMC_REST_BASE}/v1/cryptocurrency/categories",
        params={"limit": limit, "convert": "USD"},
        headers=_rest_headers(),
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json()
    categories = payload.get("data", [])

    with open(cache_file, "w") as f:
        json.dump(categories, f)
    time.sleep(_RATE_DELAY)
    return categories


def get_category_tokens(category_id: str, limit: int = 100) -> list[dict]:
    """
    Fetch tokens in a specific CMC category.

    Endpoint: GET /v1/cryptocurrency/category
    Returns: list of token dicts with symbol, id, slug, price, volume, etc.

    # CONFIRM: category endpoint returns a 'coins' list; each item has
    {id, name, symbol, slug, cmc_rank, market_cap, volume_24h,
     price, percent_change_24h, percent_change_7d}
    """
    cache_file = CACHE_DIR / f"category_{category_id}_tokens.json"
    if cache_file.exists():
        age_min = (time.time() - cache_file.stat().st_mtime) / 60
        if age_min < 20:
            with open(cache_file) as f:
                return json.load(f)

    resp = httpx.get(
        f"{CMC_REST_BASE}/v1/cryptocurrency/category",
        params={"id": category_id, "limit": limit, "convert": "USD"},
        headers=_rest_headers(),
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json()
    # Category response nests tokens in data.coins
    data = payload.get("data", {})
    coins = data.get("coins", [])

    with open(cache_file, "w") as f:
        json.dump(coins, f)
    time.sleep(_RATE_DELAY)
    return coins


# ── CMC MCP: global metrics + trending + F&G ─────────────────────────────────

def get_global_metrics() -> dict:
    """
    Fetch global market metrics from CMC REST API.
    Returns total market cap, BTC dominance, altcoin season index, F&G.

    Uses REST /v1/global-metrics/quotes/latest as primary (confirmed working).
    MCP get_global_metrics_latest attempted secondarily for F&G enrichment;
    # CONFIRM MCP 400 errors on our session (possible auth/initialize issue).
    """
    # REST primary (confirmed working per LIVE-STATUS.md)
    try:
        resp = httpx.get(
            f"{CMC_REST_BASE}/v1/global-metrics/quotes/latest",
            headers=_rest_headers(),
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json().get("data", {})
    except Exception as exc:
        log.warning("get_global_metrics REST failed (%s); trying MCP", exc)

    # MCP fallback
    try:
        return _mcp_call("get_global_metrics_latest", {})
    except Exception as exc2:
        log.warning("get_global_metrics MCP also failed (%s)", exc2)
        return {}


def get_trending_narratives() -> list[dict]:
    """
    Fetch trending crypto narratives from CMC MCP.
    Returns list of narrative/sector objects with name, sentiment, momentum.
    Falls back to [] if unavailable.

    # CONFIRM: trending_crypto_narratives returns structured narrative data
    from the CMC MCP endpoint; field names may vary.
    """
    try:
        data = _mcp_call("trending_crypto_narratives", {})
        # May return a list directly or nested under 'data' or 'narratives'
        if isinstance(data, list):
            return data
        return (
            data.get("narratives")
            or data.get("data")
            or data.get("trends")
            or []
        )
    except Exception as exc:
        log.warning("trending_narratives failed (%s) — will use empty list", exc)
        return []


def get_fear_greed() -> int:
    """
    Fetch Fear & Greed index from CMC REST.

    Endpoint: GET /v3/fear-and-greed/latest (CONFIRMED 2026-06-20 → 200 OK,
    returns {"value": 21, "value_classification": "Fear", "update_time": "..."})

    Falls back to 50 (Neutral) if unavailable.
    """
    try:
        resp = httpx.get(
            f"{CMC_REST_BASE}/v3/fear-and-greed/latest",
            headers=_rest_headers(),
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json().get("data", resp.json())
        value = data.get("value")
        if value is not None:
            return int(float(value))
    except Exception as exc:
        log.warning("get_fear_greed /v3/fear-and-greed/latest failed (%s); defaulting to 50", exc)

    log.warning("Could not fetch F&G; defaulting to 50")
    return 50


# ── CoinGecko OHLCV fallback ──────────────────────────────────────────────────

# Minimal mapping from CMC-known BEP-20 symbols → CoinGecko IDs
# Expanded at runtime via CoinGecko /search if a symbol is missing
_COINGECKO_ID_MAP: dict[str, str] = {
    "BNB":    "binancecoin",
    "CAKE":   "pancakeswap-token",
    "XVS":    "venus",
    "BAKE":   "bakerytoken",
    "TKO":    "tokocrypto",
    "DODO":   "dodo",
    "AUTO":   "auto",
    "ALPACA": "alpaca-finance",
    "BELT":   "belt",
    "EPS":    "ellipsis",
    "MDX":    "mdex",
    "BUNNY":  "pancake-bunny",
    "TWT":    "trust-wallet-token",
    "SFP":    "safepal",
    "PROM":   "prometeus",
    "WRX":    "wazirx",
    "UNFI":   "unifi-protocol-dao",
    "CTSI":   "cartesi",
    "FOR":    "the-force-protocol",
    "HERO":   "metahero",
    "ZIL":    "zilliqa",
    "REEF":   "reef",
    "DUSK":   "dusk-network",
    "MBOX":   "mobox",
    "1INCH":  "1inch",
    "ADA":    "cardano",
    "AAVE":   "aave",
    "LINK":   "chainlink",
    "ATOM":   "cosmos",
    "DOT":    "polkadot",
}

_CG_ID_CACHE: dict[str, str] = dict(_COINGECKO_ID_MAP)


def _coingecko_id(symbol: str) -> str | None:
    """Resolve a symbol to CoinGecko ID, searching if needed."""
    sym_upper = symbol.upper()
    if sym_upper in _CG_ID_CACHE:
        return _CG_ID_CACHE[sym_upper]
    # Try CoinGecko search
    try:
        resp = httpx.get(
            f"{CG_BASE}/search",
            params={"query": symbol},
            timeout=20,
        )
        resp.raise_for_status()
        coins = resp.json().get("coins", [])
        if coins:
            cg_id = coins[0]["id"]
            _CG_ID_CACHE[sym_upper] = cg_id
            log.info("Resolved %s → CoinGecko id: %s", symbol, cg_id)
            return cg_id
    except Exception as exc:
        log.warning("CoinGecko search failed for %s: %s", symbol, exc)
    return None


def get_ohlcv_coingecko(symbol: str, days: int = 365) -> list[dict]:
    """
    Fetch daily OHLCV from CoinGecko free API.

    Strategy:
    1. Try /coins/{id}/ohlc endpoint — returns real daily OHLCV candles with
       actual open, high, low, close (not approximated).
    2. Fallback: /coins/{id}/market_chart — returns close + volume only;
       open/high/low are explicitly noted as approximated from close.

    CMC OHLCV is 403 on our tier — documented fallback per CrossFlow/PulseLead pattern.

    Returns list of {timestamp, open, high, low, close, volume} dicts (daily).
    Returns [] if symbol not found or CoinGecko fails.
    """
    cache_file = CACHE_DIR / f"cg_{symbol.upper()}_{days}d.json"
    if cache_file.exists():
        age_hours = (time.time() - cache_file.stat().st_mtime) / 3600
        if age_hours < 12:
            with open(cache_file) as f:
                return json.load(f)

    cg_id = _coingecko_id(symbol)
    if not cg_id:
        log.warning("Cannot resolve %s to CoinGecko ID", symbol)
        return []

    # Strategy 1: /ohlc endpoint — real daily OHLCV candles
    # CoinGecko /ohlc returns [timestamp_ms, open, high, low, close] (no volume)
    # Supported days values: 1, 7, 14, 30, 90, 180, 365 (or "max")
    ohlc_days = days if days in (1, 7, 14, 30, 90, 180, 365) else 365
    ohlc_result: list[dict] = []
    try:
        resp_ohlc = httpx.get(
            f"{CG_BASE}/coins/{cg_id}/ohlc",
            params={"vs_currency": "usd", "days": ohlc_days},
            timeout=60,
        )
        if resp_ohlc.status_code == 200:
            ohlc_data = resp_ohlc.json()  # [[ts_ms, open, high, low, close], ...]
            if isinstance(ohlc_data, list) and ohlc_data:
                for row in ohlc_data:
                    if len(row) >= 5:
                        ts_ms, o, h, l, c = row[0], row[1], row[2], row[3], row[4]
                        dt = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).isoformat()
                        ohlc_result.append({
                            "timestamp": dt,
                            "open":   float(o),
                            "high":   float(h),
                            "low":    float(l),
                            "close":  float(c),
                            "volume": 0.0,  # ohlc endpoint omits volume; merged below
                            "symbol": symbol.upper(),
                            "ohlc_source": "coingecko_ohlc",  # real candles, not approximated
                        })
                log.info(
                    "CoinGecko /ohlc returned %d real candles for %s",
                    len(ohlc_result), symbol
                )
        time.sleep(_CG_DELAY)
    except Exception as exc:
        log.warning("CoinGecko /ohlc attempt failed for %s (%s) — trying market_chart", symbol, exc)

    # Strategy 2: /market_chart for volume enrichment (and fallback close-only OHLCV)
    try:
        resp = httpx.get(
            f"{CG_BASE}/coins/{cg_id}/market_chart",
            params={"vs_currency": "usd", "days": days, "interval": "daily"},
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
        prices  = data.get("prices", [])
        volumes = data.get("total_volumes", [])

        # Build a volume lookup by date for merging into ohlc_result
        vol_by_date: dict[str, float] = {}
        for i, (ts_ms, price) in enumerate(prices):
            dt_key = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            vol = volumes[i][1] if i < len(volumes) else 0.0
            vol_by_date[dt_key] = vol

        if ohlc_result:
            # Enrich ohlc_result with volume from market_chart
            for row in ohlc_result:
                dt_key = row["timestamp"][:10]  # YYYY-MM-DD prefix
                row["volume"] = vol_by_date.get(dt_key, 0.0)
            result = ohlc_result
        else:
            # Fallback: close-only from market_chart (open/high/low approximated)
            log.info(
                "CoinGecko /ohlc unavailable for %s — using market_chart (close-only OHLCV, "
                "open/high/low are close-price approximations for backtest purposes)",
                symbol
            )
            result = []
            for i, (ts_ms, price) in enumerate(prices):
                vol = volumes[i][1] if i < len(volumes) else 0.0
                dt  = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).isoformat()
                result.append({
                    "timestamp": dt,
                    "open":   price,
                    "high":   price,
                    "low":    price,
                    "close":  price,
                    "volume": vol,
                    "symbol": symbol.upper(),
                    "ohlc_source": "coingecko_market_chart_close_approx",  # approximated
                })

        with open(cache_file, "w") as f:
            json.dump(result, f)
        time.sleep(_CG_DELAY)
        return result

    except Exception as exc:
        log.warning("CoinGecko OHLCV failed for %s: %s", symbol, exc)
        if ohlc_result:
            # We have real OHLC candles but no volume — still better than nothing
            with open(cache_file, "w") as f:
                json.dump(ohlc_result, f)
            return ohlc_result
        return []


def fetch_ohlcv_batch(
    symbols: list[str], days: int = 365, verbose: bool = True
) -> dict[str, list[dict]]:
    """
    Fetch OHLCV for a list of symbols from CoinGecko with caching.
    Returns {symbol: [ohlcv_rows]}.
    """
    result: dict[str, list[dict]] = {}
    for i, sym in enumerate(symbols):
        if verbose:
            print(f"  Fetching OHLCV {i+1}/{len(symbols)} {sym}...")
        rows = get_ohlcv_coingecko(sym, days=days)
        result[sym] = rows
    return result
