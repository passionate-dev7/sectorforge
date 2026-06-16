"""
Tests for shared/onchain.py — live NAV reconciliation.

Unit tests mock at the web3.py boundary (w3.eth.get_balance, contract.functions).
One live smoke test (skipped if BSC_RPC_URL or CMC_API_KEY not available) verifies
the real path against a known agent address (0 balance → NAV ≈ $0 is expected).
"""
from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock, patch, PropertyMock

import pytest

from shared.onchain import (
    NAV,
    TokenPosition,
    live_nav,
    _with_retry,
    _get_decimals,
    _get_balance,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

ZERO_ADDR = "0x0000000000000000000000000000000000000000"
BSC_RPC = "https://bsc-dataseed.bnbchain.org"


def _make_mock_cmc(prices: dict) -> MagicMock:
    """Return a mock CMCClient whose .quotes() returns the given prices dict."""
    cmc = MagicMock()
    # cmc.quotes(symbols) → {"BNB": {"price": 580.0}, ...}
    def quotes_side_effect(symbols):
        return {sym: prices[sym] for sym in symbols if sym in prices}
    cmc.quotes.side_effect = quotes_side_effect
    return cmc


def _make_mock_w3(
    bnb_balance: int = 0,
    token_balances: Optional[dict[str, int]] = None,
    token_decimals: Optional[dict[str, int]] = None,
) -> MagicMock:
    """
    Return a mock Web3 instance.

    token_balances: {address_lower: raw_uint256}
    token_decimals: {address_lower: decimals}
    """
    token_balances = token_balances or {}
    token_decimals = token_decimals or {}

    w3 = MagicMock()
    w3.eth.get_balance.return_value = bnb_balance

    def make_contract(address, abi):
        contract = MagicMock()
        addr_lower = address.lower()

        # balanceOf
        bal_fn = MagicMock()
        bal_fn.call.return_value = token_balances.get(addr_lower, 0)
        contract.functions.balanceOf.return_value = bal_fn

        # decimals
        dec_fn = MagicMock()
        dec_fn.call.return_value = token_decimals.get(addr_lower, 18)
        contract.functions.decimals.return_value = dec_fn

        return contract

    w3.eth.contract.side_effect = make_contract
    return w3


# ── Unit tests ────────────────────────────────────────────────────────────────

class TestWithRetry:
    def test_succeeds_first_try(self):
        fn = MagicMock(return_value=42)
        result = _with_retry(fn, label="test")
        assert result == 42
        assert fn.call_count == 1

    def test_retries_on_exception(self):
        fn = MagicMock(side_effect=[RuntimeError("fail"), RuntimeError("fail"), 99])
        with patch("shared.onchain.time.sleep"):
            result = _with_retry(fn, label="test")
        assert result == 99
        assert fn.call_count == 3

    def test_raises_after_max_retries(self):
        fn = MagicMock(side_effect=RuntimeError("always fail"))
        with patch("shared.onchain.time.sleep"):
            with pytest.raises(RuntimeError, match="failed after"):
                _with_retry(fn, label="test")

    def test_passes_args(self):
        fn = MagicMock(return_value="ok")
        _with_retry(fn, "arg1", "arg2", label="test")
        fn.assert_called_once_with("arg1", "arg2")


class TestGetBalance:
    def test_returns_balance(self):
        contract = MagicMock()
        contract.functions.balanceOf.return_value.call.return_value = 1_000_000
        result = _get_balance(contract, ZERO_ADDR, "USDT")
        assert result == 1_000_000

    def test_returns_none_on_error(self):
        contract = MagicMock()
        contract.functions.balanceOf.side_effect = Exception("RPC error")
        with patch("shared.onchain.time.sleep"):
            result = _get_balance(contract, ZERO_ADDR, "USDT")
        assert result is None


class TestGetDecimals:
    def test_returns_decimals(self):
        contract = MagicMock()
        contract.functions.decimals.return_value.call.return_value = 6
        result = _get_decimals(contract, "USDT")
        assert result == 6

    def test_defaults_to_18_on_error(self):
        contract = MagicMock()
        contract.functions.decimals.side_effect = Exception("RPC error")
        with patch("shared.onchain.time.sleep"):
            result = _get_decimals(contract, "UNKNOWN")
        assert result == 18


class TestLiveNavMocked:
    """live_nav tests with fully mocked Web3 and CMC."""

    @patch("shared.onchain.Web3")
    def test_zero_balances_returns_zero_nav(self, MockWeb3):
        """Wallet with no in-scope tokens → NAV=0, empty positions."""
        w3 = _make_mock_w3(bnb_balance=0, token_balances={})
        MockWeb3.return_value = w3
        MockWeb3.to_checksum_address.side_effect = lambda x: x.lower()

        cmc = _make_mock_cmc({})
        nav = live_nav(ZERO_ADDR, BSC_RPC, cmc)

        assert nav.total_usd == Decimal("0")
        assert nav.positions == []
        assert nav.bnb_balance == Decimal("0")
        assert nav.timestamp  # not empty

    @patch("shared.onchain.Web3")
    def test_nav_with_usdt_balance(self, MockWeb3):
        """Wallet with 100 USDT → NAV ≈ $100."""
        from shared.universe import ELIGIBLE_RESOLVED
        usdt_addr = ELIGIBLE_RESOLVED.get("USDT", "")
        if not usdt_addr:
            pytest.skip("USDT not in ELIGIBLE_RESOLVED")

        # 100 USDT = 100_000_000 raw (6 decimals)
        w3 = _make_mock_w3(
            bnb_balance=0,
            token_balances={usdt_addr.lower(): 100_000_000},
            token_decimals={usdt_addr.lower(): 6},
        )
        MockWeb3.return_value = w3
        MockWeb3.to_checksum_address.side_effect = lambda x: x.lower()

        cmc = _make_mock_cmc({"USDT": {"price": 1.0}})
        nav = live_nav(ZERO_ADDR, BSC_RPC, cmc)

        assert nav.total_usd == pytest.approx(Decimal("100"), rel=Decimal("0.01"))
        assert len(nav.positions) == 1
        assert nav.positions[0].symbol == "USDT"
        assert nav.positions[0].balance == pytest.approx(Decimal("100"), rel=Decimal("0.01"))

    @patch("shared.onchain.Web3")
    def test_nav_bnb_balance_separate(self, MockWeb3):
        """BNB balance is tracked separately, not counted in NAV."""
        w3 = _make_mock_w3(bnb_balance=int(0.5 * 1e18), token_balances={})
        MockWeb3.return_value = w3
        MockWeb3.to_checksum_address.side_effect = lambda x: x.lower()

        cmc = _make_mock_cmc({})
        nav = live_nav(ZERO_ADDR, BSC_RPC, cmc)

        assert nav.total_usd == Decimal("0")  # BNB not in ELIGIBLE_RESOLVED
        assert nav.bnb_balance == pytest.approx(Decimal("0.5"), rel=Decimal("0.0001"))

    @patch("shared.onchain.Web3")
    def test_nav_multiple_positions(self, MockWeb3):
        """Multiple non-zero tokens sum to correct NAV."""
        from shared.universe import ELIGIBLE_RESOLVED
        usdt_addr = ELIGIBLE_RESOLVED.get("USDT", "")
        bnb_addr = ELIGIBLE_RESOLVED.get("BNB", "")
        if not usdt_addr:
            pytest.skip("USDT not in ELIGIBLE_RESOLVED")

        token_bals = {usdt_addr.lower(): 50_000_000}  # 50 USDT (6 dec)
        token_decs = {usdt_addr.lower(): 6}
        if bnb_addr:
            token_bals[bnb_addr.lower()] = int(0.1 * 1e18)  # 0.1 BNB
            token_decs[bnb_addr.lower()] = 18

        w3 = _make_mock_w3(
            bnb_balance=0,
            token_balances=token_bals,
            token_decimals=token_decs,
        )
        MockWeb3.return_value = w3
        MockWeb3.to_checksum_address.side_effect = lambda x: x.lower()

        prices = {"USDT": {"price": 1.0}}
        if bnb_addr:
            prices["BNB"] = {"price": 600.0}
        cmc = _make_mock_cmc(prices)

        nav = live_nav(ZERO_ADDR, BSC_RPC, cmc)

        assert nav.total_usd >= Decimal("50")
        assert len(nav.positions) >= 1

    @patch("shared.onchain.Web3")
    def test_nav_cmc_failure_returns_zero_prices(self, MockWeb3):
        """If CMC quotes fails, NAV is $0 but no exception raised."""
        from shared.universe import ELIGIBLE_RESOLVED
        usdt_addr = ELIGIBLE_RESOLVED.get("USDT", "")
        if not usdt_addr:
            pytest.skip("USDT not in ELIGIBLE_RESOLVED")

        w3 = _make_mock_w3(
            bnb_balance=0,
            token_balances={usdt_addr.lower(): 100_000_000},
            token_decimals={usdt_addr.lower(): 6},
        )
        MockWeb3.return_value = w3
        MockWeb3.to_checksum_address.side_effect = lambda x: x.lower()

        cmc = MagicMock()
        cmc.quotes.side_effect = RuntimeError("CMC API down")

        nav = live_nav(ZERO_ADDR, BSC_RPC, cmc)

        assert nav.total_usd == Decimal("0")

    @patch("shared.onchain.Web3")
    def test_nav_equity_point_is_tuple(self, MockWeb3):
        """equity_point is a (timestamp_str, Decimal) tuple."""
        w3 = _make_mock_w3()
        MockWeb3.return_value = w3
        MockWeb3.to_checksum_address.side_effect = lambda x: x.lower()

        nav = live_nav(ZERO_ADDR, BSC_RPC, MagicMock(quotes=MagicMock(return_value={})))

        assert isinstance(nav.equity_point, tuple)
        assert len(nav.equity_point) == 2
        ts, val = nav.equity_point
        assert isinstance(ts, str) and "T" in ts  # ISO8601
        assert isinstance(val, Decimal)

    @patch("shared.onchain.Web3")
    def test_nav_positions_sorted_by_value_desc(self, MockWeb3):
        """positions list is sorted highest value first."""
        from shared.universe import ELIGIBLE_RESOLVED
        usdt_addr = ELIGIBLE_RESOLVED.get("USDT", "")
        bnb_addr = ELIGIBLE_RESOLVED.get("BNB", "")
        if not (usdt_addr and bnb_addr):
            pytest.skip("USDT or BNB not in ELIGIBLE_RESOLVED")

        # BNB position worth $600, USDT worth $10
        w3 = _make_mock_w3(
            token_balances={
                usdt_addr.lower(): 10_000_000,          # 10 USDT (6 dec)
                bnb_addr.lower(): int(1 * 1e18),        # 1 BNB (18 dec)
            },
            token_decimals={
                usdt_addr.lower(): 6,
                bnb_addr.lower(): 18,
            },
        )
        MockWeb3.return_value = w3
        MockWeb3.to_checksum_address.side_effect = lambda x: x.lower()

        cmc = _make_mock_cmc({
            "USDT": {"price": 1.0},
            "BNB": {"price": 600.0},
        })

        nav = live_nav(ZERO_ADDR, BSC_RPC, cmc)

        assert len(nav.positions) == 2
        assert nav.positions[0].value_usd > nav.positions[1].value_usd

    @patch("shared.onchain.Web3")
    def test_nav_timestamp_is_iso8601(self, MockWeb3):
        w3 = _make_mock_w3()
        MockWeb3.return_value = w3
        MockWeb3.to_checksum_address.side_effect = lambda x: x.lower()

        nav = live_nav(ZERO_ADDR, BSC_RPC, MagicMock(quotes=MagicMock(return_value={})))

        # ISO8601: contains 'T' and '+' or 'Z'
        assert "T" in nav.timestamp
        assert "2026" in nav.timestamp or "202" in nav.timestamp  # year check

    @patch("shared.onchain.Web3")
    def test_nav_bnb_error_graceful(self, MockWeb3):
        """BNB balance failure is caught; NAV still returns."""
        w3 = _make_mock_w3()
        w3.eth.get_balance.side_effect = Exception("RPC timeout")
        MockWeb3.return_value = w3
        MockWeb3.to_checksum_address.side_effect = lambda x: x.lower()

        with patch("shared.onchain.time.sleep"):
            nav = live_nav(ZERO_ADDR, BSC_RPC, MagicMock(quotes=MagicMock(return_value={})))

        assert nav.bnb_balance == Decimal("0")


# ── Live smoke test (skipped if no network / creds) ───────────────────────────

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

_NEEDS_LIVE = pytest.mark.skipif(
    not (os.environ.get("CMC_API_KEY") and os.environ.get("BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")),
    reason="CMC_API_KEY or BSC_RPC_URL not set — skipping live onchain tests",
)

# Known agent addresses (0 balance = NAV≈0 expected, but proves the path)
_AEGIS_ADDR = "0x23D9075802101C1fdA3778656c7d30f53a6809c4"


@_NEEDS_LIVE
def test_live_nav_aegis_smoke():
    """
    Live smoke test: scan AEGIS wallet (expected 0 balance).
    Proves the eth_call path reaches BSC mainnet and CMC pricing works.
    NAV will be ~$0 since the wallet is unfunded.
    """
    from shared.cmc import CMCClient

    key = os.environ["CMC_API_KEY"]
    rpc = os.environ.get("BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")

    with CMCClient(api_key=key) as cmc:
        nav = live_nav(_AEGIS_ADDR, rpc, cmc)

    print(f"\n[LIVE] AEGIS NAV: ${float(nav.total_usd):.4f}")
    print(f"[LIVE] BNB balance: {float(nav.bnb_balance):.6f}")
    print(f"[LIVE] Positions with balance: {len(nav.positions)}")
    print(f"[LIVE] Timestamp: {nav.timestamp}")

    # Assertions: path worked, types are correct
    assert isinstance(nav.total_usd, Decimal)
    assert isinstance(nav.bnb_balance, Decimal)
    assert isinstance(nav.positions, list)
    assert nav.total_usd >= Decimal("0")
    assert nav.bnb_balance >= Decimal("0")
    assert isinstance(nav.equity_point, tuple)
    # Unfunded wallet → NAV should be 0 or very close
    assert nav.total_usd < Decimal("1"), (
        f"Expected near-zero NAV for unfunded wallet, got ${nav.total_usd}"
    )
