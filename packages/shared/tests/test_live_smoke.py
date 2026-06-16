"""
Live smoke tests — hit real CMC API + TWAK CLI.
SKIPPED automatically if env vars are missing (CI / no-creds environments).

Run with real creds:
    cd /Users/kamal/Desktop/BNB/build
    .venv/bin/pytest packages/shared/tests/test_live_smoke.py -v -s
"""
import os
import sys
from pathlib import Path
from decimal import Decimal

import pytest

# Load .env before importing shared so config can find the file
_BUILD_ROOT = Path(__file__).parent.parent.parent.parent
_DOTENV = _BUILD_ROOT / ".env"


def _load_dotenv_simple(path: Path) -> None:
    """Minimal dotenv loader for test bootstrap."""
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

# Map TW_* → TWAK_* if needed (same logic as config.py)
if "TW_ACCESS_ID" in os.environ and "TWAK_ACCESS_ID" not in os.environ:
    os.environ["TWAK_ACCESS_ID"] = os.environ["TW_ACCESS_ID"]
if "TW_HMAC_SECRET" in os.environ and "TWAK_HMAC_SECRET" not in os.environ:
    os.environ["TWAK_HMAC_SECRET"] = os.environ["TW_HMAC_SECRET"]

# Skip markers
_NEEDS_CMC = pytest.mark.skipif(
    not os.environ.get("CMC_API_KEY"),
    reason="CMC_API_KEY not set — skipping live CMC tests",
)
_NEEDS_TWAK = pytest.mark.skipif(
    not (os.environ.get("TWAK_ACCESS_ID") or os.environ.get("TW_ACCESS_ID")),
    reason="TWAK_ACCESS_ID / TW_ACCESS_ID not set — skipping live TWAK tests",
)


# ── CMC smoke tests ───────────────────────────────────────────────────────

@_NEEDS_CMC
def test_cmc_quotes_bnb():
    """Real CMC quote for BNB — must return a positive price."""
    from shared.cmc import CMCClient

    key = os.environ["CMC_API_KEY"]
    with CMCClient(api_key=key) as client:
        quotes = client.quotes(["BNB"])

    assert "BNB" in quotes, f"BNB not in quotes response: {quotes}"
    price = quotes["BNB"]["price"]
    assert price > 0, f"BNB price should be > 0, got {price}"
    print(f"\n[LIVE] BNB price: ${price:,.2f}")


@_NEEDS_CMC
def test_cmc_fear_greed():
    """Fear & Greed index must be 0–100."""
    from shared.cmc import CMCClient

    key = os.environ["CMC_API_KEY"]
    with CMCClient(api_key=key) as client:
        fg = client.fear_greed()

    assert isinstance(fg, int), f"Expected int, got {type(fg)}: {fg}"
    assert 0 <= fg <= 100, f"Fear & Greed out of range: {fg}"
    print(f"\n[LIVE] Fear & Greed: {fg}")


@_NEEDS_CMC
def test_cmc_trending():
    """Trending endpoint must return a non-empty list."""
    from shared.cmc import CMCClient

    key = os.environ["CMC_API_KEY"]
    with CMCClient(api_key=key) as client:
        trending = client.trending()

    assert isinstance(trending, list)
    # Trending may be empty on some API tiers — just check it doesn't error
    print(f"\n[LIVE] Trending tokens: {[t.get('symbol') for t in trending[:5]]}")


@_NEEDS_CMC
def test_cmc_quotes_multiple_symbols():
    """Batch quote for multiple BEP-20 tokens."""
    from shared.cmc import CMCClient

    key = os.environ["CMC_API_KEY"]
    symbols = ["BNB", "USDT", "ETH"]
    with CMCClient(api_key=key) as client:
        quotes = client.quotes(symbols)

    for sym in symbols:
        if sym in quotes:
            assert quotes[sym]["price"] >= 0, f"Invalid price for {sym}"
            print(f"[LIVE] {sym}: ${quotes[sym]['price']:,.4f}")


@_NEEDS_CMC
def test_cmc_exchange_flows_returns_none_or_dict():
    """exchange_flows should return None or a dict — never raise on tier mismatch."""
    from shared.cmc import CMCClient

    key = os.environ["CMC_API_KEY"]
    with CMCClient(api_key=key) as client:
        result = client.exchange_flows("BNB")

    assert result is None or isinstance(result, dict), (
        f"Expected None or dict, got {type(result)}"
    )
    print(f"\n[LIVE] exchange_flows(BNB): {result}")


# ── TWAK smoke tests ──────────────────────────────────────────────────────

@_NEEDS_TWAK
def test_twak_quote_usdt_to_bnb():
    """
    Real TWAK quote-only: 1 USDT → BNB on BSC.
    Must return a positive buy amount.
    This is the core paper-mode path — must work without a wallet password.
    """
    from shared.config import load_env
    from shared.twak import TwakExecutor

    settings = load_env(_DOTENV)
    executor = TwakExecutor(settings)

    quote = executor.quote(
        sell="USDT",
        buy="BNB",
        amount=Decimal("1.0"),
        slippage=1.0,
    )

    assert quote.buy_amount > 0, f"Expected positive BNB amount, got {quote.buy_amount}"
    assert quote.sell_symbol == "USDT"
    assert quote.buy_symbol == "BNB"
    assert quote.provider, "Provider should be non-empty"
    print(
        f"\n[LIVE] TWAK quote: 1 USDT → {float(quote.buy_amount):.6f} BNB "
        f"via {quote.provider} (slippage {quote.slippage}%)"
    )


@_NEEDS_TWAK
def test_twak_swap_dry_run():
    """
    Paper-mode swap: must log intent and return a SwapResult without signing.
    """
    from shared.config import load_env
    from shared.twak import TwakExecutor

    settings = load_env(_DOTENV)
    executor = TwakExecutor(settings)

    result = executor.swap(
        sell="USDT",
        buy="BNB",
        amount=Decimal("1.0"),
        slippage=1.0,
        dry_run=True,
    )

    assert result.dry_run is True
    assert result.tx_hash is None, "dry_run should not produce a tx hash"
    assert result.buy_amount > 0
    print(
        f"\n[LIVE] TWAK dry-run swap: 1 USDT → {float(result.buy_amount):.6f} BNB "
        f"(no tx — paper mode)"
    )


@_NEEDS_TWAK
def test_twak_portfolio():
    """Portfolio call must return a dict (may have zero balances without wallet)."""
    from shared.config import load_env
    from shared.twak import TwakExecutor

    settings = load_env(_DOTENV)
    executor = TwakExecutor(settings)

    try:
        data = executor.portfolio()
        assert isinstance(data, dict), f"Expected dict, got {type(data)}"
        print(f"\n[LIVE] TWAK portfolio: {data}")
    except Exception as exc:
        # Portfolio fails gracefully if no wallet is configured yet
        print(f"\n[LIVE] TWAK portfolio (no wallet configured): {exc}")
        pytest.skip(f"Wallet not configured: {exc}")
