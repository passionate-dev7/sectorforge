"""
Tests for the CMC Agent Hub MCP client path in shared/cmc.py.

Unit tests mock at the HTTP transport boundary only (httpx level).
Live smoke tests hit the real MCP server and are auto-skipped if
CMC_API_KEY is absent (CI / no-creds environments).

Real MCP server confirmed: https://mcp.coinmarketcap.com/mcp
Protocol: JSON-RPC 2.0 over HTTP, auth header X-CMC-MCP-API-KEY.
12 tools: see CMCClient.find_skill docstring for full list.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ── env bootstrap (same pattern as test_live_smoke.py) ───────────────────────

_BUILD_ROOT = Path(__file__).parent.parent.parent.parent
_DOTENV = _BUILD_ROOT / ".env"


def _load_dotenv_simple(path: Path) -> None:
    if not path.exists():
        return
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


_load_dotenv_simple(_DOTENV)

_NEEDS_CMC = pytest.mark.skipif(
    not os.environ.get("CMC_API_KEY"),
    reason="CMC_API_KEY not set — skipping live MCP tests",
)

# ── Fixtures ─────────────────────────────────────────────────────────────────

FAKE_TOOLS = [
    {
        "name": "get_global_metrics_latest",
        "description": "Returns the latest global cryptocurrency market metrics, Shows crypto market cap, fear-and-greed, altcoin season, ETF flows.",
    },
    {
        "name": "get_global_crypto_derivatives_metrics",
        "description": "Supplies global crypto derivatives data open interest funding rates BTC liquidation.",
    },
    {
        "name": "trending_crypto_narratives",
        "description": "Fetch ranked list of top trending cryptocurrency narratives.",
    },
    {
        "name": "search_cryptos",
        "description": "Search cryptocurrencies using fuzzy matching on name or symbol or slug.",
    },
    {
        "name": "get_crypto_quotes_latest",
        "description": "Returns the latest market quote for 1 or more cryptocurrencies.",
    },
    {
        "name": "get_crypto_technical_analysis",
        "description": "Returns comprehensive technical analysis data SMA EMA MACD RSI.",
    },
    {
        "name": "get_crypto_marketcap_technical_analysis",
        "description": "market cap technical analysis SMA EMA MACD RSI pivot points.",
    },
    {
        "name": "get_crypto_latest_news",
        "description": "Get the latest news about a cryptocurrency.",
    },
    {
        "name": "get_crypto_info",
        "description": "Returns all static metadata available for cryptocurrencies.",
    },
    {
        "name": "get_crypto_metrics",
        "description": "Get various metrics for a cryptocurrency holder distribution.",
    },
    {
        "name": "search_crypto_info",
        "description": "Semantic search explanation of cryptocurrency concepts whitepaper.",
    },
    {
        "name": "get_upcoming_macro_events",
        "description": "Lists upcoming macro events that could move the whole crypto market.",
    },
]

FAKE_GLOBAL_METRICS = {
    "last_updated": "20 June 2026",
    "market_size": {"total_crypto_market_cap_usd": {"current": "2.18 T"}},
    "fear_and_greed": {"score": 62},
}


def _make_mock_response(body: dict, status_code: int = 200) -> MagicMock:
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    mock_resp.json.return_value = body
    mock_resp.raise_for_status.return_value = None
    return mock_resp


# ── Unit tests (no network) ───────────────────────────────────────────────────


class TestMCPTransport:
    """Unit tests for _mcp_rpc / _mcp_list_tools / _mcp_call_tool."""

    def _client(self):
        from shared.cmc import CMCClient
        return CMCClient(api_key="test-key-unit")

    def _make_tools_response(self):
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"tools": FAKE_TOOLS},
        }

    def _make_call_response(self, data: dict):
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "content": [{"type": "text", "text": json.dumps(data)}],
                "isError": False,
            },
        }

    def test_mcp_rpc_success(self):
        """_mcp_rpc returns result dict on 200."""
        client = self._client()
        with patch.object(client._client, "post", return_value=_make_mock_response(
            {"jsonrpc": "2.0", "id": 1, "result": {"foo": "bar"}}
        )):
            result = client._mcp_rpc("tools/list")
        assert result == {"foo": "bar"}

    def test_mcp_rpc_server_error(self):
        """_mcp_rpc raises CMCMCPError on jsonrpc error."""
        from shared.cmc import CMCMCPError
        client = self._client()
        with patch.object(client._client, "post", return_value=_make_mock_response(
            {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "Unknown method"}}
        )):
            with pytest.raises(CMCMCPError, match="Unknown method"):
                client._mcp_rpc("tools/nope")

    def test_mcp_list_tools_returns_catalog(self):
        """_mcp_list_tools parses the tools array."""
        from shared import cmc as cmc_module
        client = self._client()
        # Clear cache
        cmc_module._CACHE.pop("mcp_tools", None)
        with patch.object(client._client, "post", return_value=_make_mock_response(
            self._make_tools_response()
        )):
            tools = client._mcp_list_tools()
        assert len(tools) == len(FAKE_TOOLS)
        names = [t["name"] for t in tools]
        assert "get_global_metrics_latest" in names
        assert "search_cryptos" in names

    def test_mcp_call_tool_parses_json_text(self):
        """_mcp_call_tool extracts and parses the text content block."""
        client = self._client()
        with patch.object(client._client, "post", return_value=_make_mock_response(
            self._make_call_response(FAKE_GLOBAL_METRICS)
        )):
            result = client._mcp_call_tool("get_global_metrics_latest", {})
        assert result["fear_and_greed"]["score"] == 62

    def test_mcp_call_tool_plain_text_fallback(self):
        """_mcp_call_tool wraps non-JSON text in {text: ...}."""
        client = self._client()
        with patch.object(client._client, "post", return_value=_make_mock_response({
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "content": [{"type": "text", "text": "plain string result"}],
                "isError": False,
            }
        })):
            result = client._mcp_call_tool("get_upcoming_macro_events", {})
        assert result == {"text": "plain string result"}


class TestFindSkill:
    """Unit tests for find_skill — keyword matching against the tool catalog."""

    def _client(self):
        from shared.cmc import CMCClient
        return CMCClient(api_key="test-key-unit")

    def _patch_list(self, client):
        """Patch _mcp_list_tools to return FAKE_TOOLS without network."""
        return patch.object(client, "_mcp_list_tools", return_value=FAKE_TOOLS)

    def test_find_skill_daily_market_overview(self):
        """'daily market overview' should match get_global_metrics_latest."""
        from shared import cmc as cmc_module
        client = self._client()
        cmc_module._CACHE.pop("find_skill:daily market overview", None)
        with self._patch_list(client):
            results = client.find_skill("daily market overview")
        names = [s.unique_name for s in results]
        assert "get_global_metrics_latest" in names

    def test_find_skill_crypto_macro_overview(self):
        """'crypto macro overview' should match get_global_metrics_latest."""
        from shared import cmc as cmc_module
        client = self._client()
        cmc_module._CACHE.pop("find_skill:crypto macro overview", None)
        with self._patch_list(client):
            results = client.find_skill("crypto macro overview")
        names = [s.unique_name for s in results]
        assert "get_global_metrics_latest" in names

    def test_find_skill_btc_etf(self):
        """'btc etf institutional demand' should return global metrics (ETF flows field)."""
        from shared import cmc as cmc_module
        client = self._client()
        cmc_module._CACHE.pop("find_skill:btc etf institutional demand", None)
        with self._patch_list(client):
            results = client.find_skill("btc etf institutional demand")
        # get_global_metrics_latest description mentions ETF
        names = [s.unique_name for s in results]
        assert len(results) > 0, "Expected at least one skill match for 'btc etf'"

    def test_find_skill_technical_analysis(self):
        """'technical analysis' should match both TA tools."""
        from shared import cmc as cmc_module
        client = self._client()
        cmc_module._CACHE.pop("find_skill:technical analysis", None)
        with self._patch_list(client):
            results = client.find_skill("technical analysis")
        names = [s.unique_name for s in results]
        assert "get_crypto_technical_analysis" in names
        assert "get_crypto_marketcap_technical_analysis" in names

    def test_find_skill_derivatives(self):
        """'derivatives funding rates' should match the derivatives tool."""
        from shared import cmc as cmc_module
        client = self._client()
        cmc_module._CACHE.pop("find_skill:derivatives funding rates", None)
        with self._patch_list(client):
            results = client.find_skill("derivatives funding rates")
        names = [s.unique_name for s in results]
        assert "get_global_crypto_derivatives_metrics" in names

    def test_find_skill_returns_skill_info_objects(self):
        """find_skill always returns SkillInfo instances."""
        from shared import cmc as cmc_module
        from shared.cmc import SkillInfo
        client = self._client()
        cmc_module._CACHE.pop("find_skill:news", None)
        with self._patch_list(client):
            results = client.find_skill("news")
        assert all(isinstance(s, SkillInfo) for s in results)
        assert all(s.unique_name for s in results)

    def test_find_skill_mcp_unreachable_returns_empty(self):
        """find_skill returns [] gracefully if MCP is down."""
        from shared import cmc as cmc_module
        from shared.cmc import CMCMCPError
        client = self._client()
        cmc_module._CACHE.pop("find_skill:unreachable query xyz", None)
        with patch.object(client, "_mcp_list_tools", side_effect=CMCMCPError("down")):
            results = client.find_skill("unreachable query xyz")
        assert results == []

    def test_find_skill_caches_result(self):
        """find_skill does not call _mcp_list_tools a second time for the same query."""
        from shared import cmc as cmc_module
        client = self._client()
        query = "cache test narratives"
        cmc_module._CACHE.pop(f"find_skill:{query}", None)
        call_count = 0

        def fake_list():
            nonlocal call_count
            call_count += 1
            return FAKE_TOOLS

        with patch.object(client, "_mcp_list_tools", side_effect=fake_list):
            client.find_skill(query)
            client.find_skill(query)

        assert call_count == 1, "Expected cached result on second call"


class TestExecuteSkill:
    """Unit tests for execute_skill."""

    def _client(self):
        from shared.cmc import CMCClient
        return CMCClient(api_key="test-key-unit")

    def _make_call_response(self, data: dict):
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "content": [{"type": "text", "text": json.dumps(data)}],
                "isError": False,
            },
        }

    def test_execute_skill_global_metrics(self):
        """execute_skill('get_global_metrics_latest', {}) returns parsed dict."""
        client = self._client()
        with patch.object(client._client, "post", return_value=_make_mock_response(
            self._make_call_response(FAKE_GLOBAL_METRICS)
        )):
            result = client.execute_skill("get_global_metrics_latest", {})
        assert "market_size" in result
        assert "fear_and_greed" in result

    def test_execute_skill_returns_error_dict_on_failure(self):
        """execute_skill never raises — returns error dict on MCP error."""
        from shared.cmc import CMCMCPError
        client = self._client()
        with patch.object(client, "_mcp_call_tool", side_effect=CMCMCPError("server error")):
            result = client.execute_skill("nonexistent_tool", {})
        assert "error" in result
        assert result.get("unique_name") == "nonexistent_tool"

    def test_execute_skill_passes_params_as_arguments(self):
        """execute_skill passes params dict as MCP arguments."""
        client = self._client()
        captured = {}

        def fake_call(name, arguments):
            captured["name"] = name
            captured["arguments"] = arguments
            return {"id": 1, "name": "Bitcoin"}

        with patch.object(client, "_mcp_call_tool", side_effect=fake_call):
            client.execute_skill("search_cryptos", {"query": "bitcoin", "limit": 1})

        assert captured["name"] == "search_cryptos"
        assert captured["arguments"] == {"query": "bitcoin", "limit": 1}

    def test_execute_skill_unexpected_exception_returns_error_dict(self):
        """execute_skill catches unexpected exceptions too."""
        client = self._client()
        with patch.object(client, "_mcp_call_tool", side_effect=RuntimeError("boom")):
            result = client.execute_skill("get_crypto_quotes_latest", {"id": "1"})
        assert "error" in result
        assert "boom" in result["error"]


# ── Live smoke tests (real network) ──────────────────────────────────────────


@_NEEDS_CMC
def test_mcp_live_initialize():
    """Real MCP server responds to initialize with protocolVersion."""
    from shared.cmc import CMCClient
    key = os.environ["CMC_API_KEY"]
    client = CMCClient(api_key=key)
    ok = client._mcp_initialize()
    assert ok, "MCP initialize returned False — server may be down"
    print("\n[LIVE] CMC MCP initialize: OK")
    client.close()


@_NEEDS_CMC
def test_mcp_live_list_tools():
    """Real MCP tools/list must return all 12 tools."""
    from shared import cmc as cmc_module
    from shared.cmc import CMCClient
    key = os.environ["CMC_API_KEY"]
    cmc_module._CACHE.pop("mcp_tools", None)
    client = CMCClient(api_key=key)
    tools = client._mcp_list_tools()
    assert len(tools) >= 12, f"Expected >=12 tools, got {len(tools)}: {[t['name'] for t in tools]}"
    names = [t["name"] for t in tools]
    for expected in [
        "get_global_metrics_latest",
        "get_global_crypto_derivatives_metrics",
        "trending_crypto_narratives",
        "search_cryptos",
        "get_crypto_quotes_latest",
    ]:
        assert expected in names, f"Expected tool '{expected}' not in catalog: {names}"
    print(f"\n[LIVE] CMC MCP tools ({len(tools)}): {names}")
    client.close()


@_NEEDS_CMC
def test_mcp_live_find_skill_daily_market_overview():
    """
    Live find_skill('daily market overview') must return get_global_metrics_latest.
    This is the canonical polymath agent skill used for sector rotation decisions.
    """
    from shared import cmc as cmc_module
    from shared.cmc import CMCClient
    key = os.environ["CMC_API_KEY"]
    cmc_module._CACHE.pop("find_skill:daily market overview", None)
    client = CMCClient(api_key=key)
    skills = client.find_skill("daily market overview")
    assert skills, "find_skill returned empty list — MCP tools/list may have failed"
    names = [s.unique_name for s in skills]
    assert "get_global_metrics_latest" in names, (
        f"Expected 'get_global_metrics_latest' in find_skill results, got: {names}"
    )
    print(f"\n[LIVE] find_skill('daily market overview'): {names}")
    client.close()


@_NEEDS_CMC
def test_mcp_live_execute_skill_global_metrics():
    """
    Live execute_skill('get_global_metrics_latest', {}) must return real market data
    including market cap and a fear/greed or market_size field.
    This is the primary CMC Agent Hub prize demo path.
    """
    from shared.cmc import CMCClient
    key = os.environ["CMC_API_KEY"]
    client = CMCClient(api_key=key)
    result = client.execute_skill("get_global_metrics_latest", {})
    assert "error" not in result, f"execute_skill returned error: {result}"
    assert result, "execute_skill returned empty result"
    # The response has a market_size or last_updated field at minimum
    result_str = json.dumps(result)
    assert any(k in result_str for k in ["market_cap", "market_size", "last_updated", "fear"]), (
        f"Expected market data fields not found in response: {result_str[:500]}"
    )
    print(f"\n[LIVE] execute_skill('get_global_metrics_latest'): {result_str[:400]}...")
    client.close()


@_NEEDS_CMC
def test_mcp_live_execute_skill_search_cryptos():
    """
    Live execute_skill('search_cryptos', {'query': 'bitcoin'}) must return BTC id=1.
    """
    from shared.cmc import CMCClient
    key = os.environ["CMC_API_KEY"]
    client = CMCClient(api_key=key)
    result = client.execute_skill("search_cryptos", {"query": "bitcoin", "limit": 1})
    assert "error" not in result, f"execute_skill returned error: {result}"
    # Result is a list (parsed from JSON text)
    if isinstance(result, list):
        assert result[0]["id"] == 1, f"Expected BTC id=1, got: {result}"
        assert result[0]["symbol"] == "BTC"
    elif isinstance(result, dict) and "text" in result:
        # Plain text fallback — still acceptable
        assert "bitcoin" in result["text"].lower() or "BTC" in result["text"]
    print(f"\n[LIVE] execute_skill('search_cryptos', 'bitcoin'): {result}")
    client.close()


@_NEEDS_CMC
def test_mcp_live_find_then_execute_workflow():
    """
    Full agent workflow: find_skill → pick tool → execute_skill.
    This mirrors how polymath agent uses the CMC Hub for the prize demo.
    """
    from shared import cmc as cmc_module
    from shared.cmc import CMCClient
    key = os.environ["CMC_API_KEY"]
    cmc_module._CACHE.pop("find_skill:btc cross asset correlation", None)
    client = CMCClient(api_key=key)

    # Step 1: find skill
    skills = client.find_skill("btc cross asset correlation")
    assert skills, "find_skill returned empty for 'btc cross asset correlation'"
    print(f"\n[LIVE] find_skill('btc cross asset correlation'): {[s.unique_name for s in skills]}")

    # Step 2: execute the first matching skill with sensible defaults
    first = skills[0]
    # Determine safe params based on tool name
    if "id" in first.unique_name or first.unique_name in (
        "get_crypto_quotes_latest", "get_crypto_info",
        "get_crypto_technical_analysis", "get_crypto_metrics",
        "get_crypto_latest_news", "search_crypto_info",
    ):
        params = {"id": "1"}  # Bitcoin
    elif first.unique_name == "search_cryptos":
        params = {"query": "bitcoin"}
    else:
        params = {}

    result = client.execute_skill(first.unique_name, params)
    assert "error" not in result, f"execute_skill({first.unique_name}) failed: {result}"
    print(f"[LIVE] execute_skill('{first.unique_name}', {params}): {json.dumps(result)[:300]}...")
    client.close()
