"""
Tests for shared/execution.py — multi-backend Executor (paper/fork/testnet/live).

All tests are fully offline. No real network calls, no TWAK subprocess,
no Anvil. Mocking is done at the web3 and TwakExecutor boundaries.
"""
from __future__ import annotations

import os
from decimal import Decimal
from typing import Optional
from unittest.mock import MagicMock, patch, call

import pytest

from shared.config import Settings
from shared.execution import (
    make_executor,
    ExecutorUnavailableError,
    PaperExecutor,
    ForkExecutor,
    TestnetExecutor,
    LiveExecutor,
)
from shared.twak import Quote, SwapResult


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_settings(**overrides) -> Settings:
    base = dict(
        cmc_api_key="test",
        twak_access_id="tid",
        twak_secret="tsec",
        twak_config_path=None,
        bsc_rpc_url="http://bsc-test",
        agent_wallet_address="0x23D9075802101C1fdA3778656c7d30f53a6809c4",
        x402_wallet_address=None,
        x402_network="base",
        bsc_chain_id=56,
        megafuel_paymaster_url=None,
        twak_wallet_password_main=None,
        twak_wallet_password_sk=None,
        twak_wallet_password_aarav=None,
    )
    base.update(overrides)
    return Settings(**base)


def _fake_quote(
    sell: str = "USDT",
    buy: str = "BNB",
    sell_amount: Decimal = Decimal("100"),
    buy_amount: Decimal = Decimal("0.17"),
) -> Quote:
    return Quote(
        sell_symbol=sell,
        buy_symbol=buy,
        sell_amount=sell_amount,
        buy_amount=buy_amount,
        price=buy_amount / sell_amount if sell_amount else Decimal("0"),
        provider="pancakeswap",
        slippage=1.0,
        gas_estimate="200000",
        chain="bsc",
        raw={},
    )


def _fake_swap_result(dry_run: bool = True, tx_hash: Optional[str] = None) -> SwapResult:
    return SwapResult(
        tx_hash=tx_hash,
        sell_symbol="USDT",
        buy_symbol="BNB",
        sell_amount=Decimal("100"),
        buy_amount=Decimal("0.17"),
        provider="pancakeswap",
        chain="bsc",
        dry_run=dry_run,
        raw={},
    )


def _make_mock_w3(chain_id: int = 56, connected: bool = True) -> MagicMock:
    """Build a mock Web3 instance."""
    w3 = MagicMock()
    w3.is_connected.return_value = connected
    w3.eth.chain_id = chain_id
    # Mock contract setup
    mock_contract = MagicMock()
    mock_contract.functions.decimals.return_value.call.return_value = 18
    mock_contract.functions.balanceOf.return_value.call.return_value = 0
    w3.eth.contract.return_value = mock_contract
    w3.provider.make_request.return_value = {"result": None}
    w3.middleware_onion.inject = MagicMock()
    return w3


# ---------------------------------------------------------------------------
# TestMakeExecutor
# ---------------------------------------------------------------------------

class TestMakeExecutor:
    """make_executor() factory returns the right backend class."""

    def test_make_executor_paper_mode(self):
        ex = make_executor("paper", _make_settings())
        assert isinstance(ex, PaperExecutor)

    def test_make_executor_fork_mode(self):
        mock_w3 = _make_mock_w3(chain_id=56, connected=True)
        with patch("shared.execution._w3_connect", return_value=mock_w3):
            ex = make_executor("fork", _make_settings())
        assert isinstance(ex, ForkExecutor)

    def test_make_executor_testnet_mode(self, monkeypatch):
        monkeypatch.setenv("TESTNET_PRIVATE_KEY", "0x" + "a" * 64)
        mock_w3 = _make_mock_w3(chain_id=97, connected=True)
        with patch("shared.execution._w3_connect", return_value=mock_w3):
            ex = make_executor("testnet", _make_settings())
        assert isinstance(ex, TestnetExecutor)

    def test_make_executor_live_mode(self):
        ex = make_executor("live", _make_settings())
        assert isinstance(ex, LiveExecutor)

    def test_make_executor_invalid_mode(self):
        with pytest.raises(ValueError, match="unknown mode"):
            make_executor("nonsense", _make_settings())


# ---------------------------------------------------------------------------
# TestPaperExecutor
# ---------------------------------------------------------------------------

class TestPaperExecutor:
    """PaperExecutor delegates to TwakExecutor but never broadcasts."""

    def _make_paper(self, settings: Optional[Settings] = None) -> PaperExecutor:
        paper = PaperExecutor(settings or _make_settings())
        return paper

    def test_paper_swap_calls_twak_quote(self):
        """swap() calls TwakExecutor.quote() and wraps result as dry_run=True."""
        q = _fake_quote()
        mock_twak = MagicMock()
        mock_twak.quote.return_value = q

        paper = self._make_paper()
        paper._twak = mock_twak

        result = paper.swap("USDT", "BNB", Decimal("100"))

        mock_twak.quote.assert_called_once()
        assert result.dry_run is True
        assert result.buy_amount == q.buy_amount

    def test_paper_swap_returns_dry_run_true(self):
        """dry_run is always True regardless of call arguments."""
        q = _fake_quote()
        mock_twak = MagicMock()
        mock_twak.quote.return_value = q

        paper = self._make_paper()
        paper._twak = mock_twak

        result = paper.swap("USDT", "BNB", Decimal("50"))
        assert result.dry_run is True
        assert result.tx_hash is None

    def test_paper_balance_parses_portfolio(self):
        """balance() returns Decimal from portfolio() balances list."""
        mock_twak = MagicMock()
        mock_twak.portfolio.return_value = {
            "balances": [{"symbol": "USDT", "amount": "100", "usd": "100"}]
        }

        paper = self._make_paper()
        paper._twak = mock_twak
        # Bypass TTL cache so _get_portfolio() calls portfolio() fresh
        paper._portfolio_cache = None

        bal = paper.balance("USDT")
        assert bal == Decimal("100")

    def test_paper_balance_unknown_token_returns_zero(self):
        """Token not in portfolio → balance() returns Decimal('0')."""
        mock_twak = MagicMock()
        mock_twak.portfolio.return_value = {
            "balances": [{"symbol": "USDT", "amount": "100", "usd": "100"}]
        }

        paper = self._make_paper()
        paper._twak = mock_twak
        paper._portfolio_cache = None

        bal = paper.balance("WBTC")
        assert bal == Decimal("0")

    def test_paper_balance_on_twak_error(self):
        """portfolio() raising → balance() returns Decimal('0'), no exception."""
        mock_twak = MagicMock()
        mock_twak.portfolio.side_effect = RuntimeError("TWAK unavailable")

        paper = self._make_paper()
        paper._twak = mock_twak
        paper._portfolio_cache = None

        bal = paper.balance("USDT")
        assert bal == Decimal("0")

    def test_paper_nav_sums_usd(self):
        """nav() sums the 'usd' fields from portfolio balances."""
        mock_twak = MagicMock()
        mock_twak.portfolio.return_value = {
            "balances": [
                {"symbol": "USDT", "amount": "50", "usd": "50"},
                {"symbol": "BNB", "amount": "0.1", "usd": "50"},
            ]
        }

        paper = self._make_paper()
        paper._twak = mock_twak
        paper._portfolio_cache = None

        assert paper.nav() == Decimal("100")

    def test_paper_nav_zero_on_error(self):
        """nav() returns Decimal('0') when portfolio() raises."""
        mock_twak = MagicMock()
        mock_twak.portfolio.side_effect = RuntimeError("TWAK down")

        paper = self._make_paper()
        paper._twak = mock_twak
        paper._portfolio_cache = None

        assert paper.nav() == Decimal("0")

    def test_paper_swap_on_twak_error(self):
        """quote() raising → swap() returns a zero-amount dry-run SwapResult."""
        mock_twak = MagicMock()
        mock_twak.quote.side_effect = RuntimeError("TWAK unreachable")

        paper = self._make_paper()
        paper._twak = mock_twak

        result = paper.swap("USDT", "BNB", Decimal("100"))
        assert result.dry_run is True
        assert result.buy_amount == Decimal("0")
        assert result.tx_hash is None


# ---------------------------------------------------------------------------
# TestForkExecutor
# ---------------------------------------------------------------------------

class TestForkExecutorInit:
    """ForkExecutor requires a running Anvil fork."""

    def test_fork_executor_raises_when_anvil_unreachable(self):
        """is_connected() → False → ExecutorUnavailableError on __init__."""
        mock_w3 = _make_mock_w3(connected=False)
        with patch("shared.execution._w3_connect", return_value=mock_w3):
            with pytest.raises(ExecutorUnavailableError):
                ForkExecutor(_make_settings())

    def test_fork_executor_passes_when_anvil_connected(self):
        """is_connected() → True → no error on instantiation."""
        mock_w3 = _make_mock_w3(chain_id=56, connected=True)
        with patch("shared.execution._w3_connect", return_value=mock_w3):
            ex = ForkExecutor(_make_settings())
        assert ex is not None

    def test_fork_balance_reads_erc20(self):
        """balance('USDT') calls balanceOf via mock contract, returns correct Decimal."""
        mock_w3 = _make_mock_w3(chain_id=56, connected=True)
        # USDT has 18 decimals in mock; raw=1000 * 10**18
        mock_contract = MagicMock()
        mock_contract.functions.decimals.return_value.call.return_value = 18
        mock_contract.functions.balanceOf.return_value.call.return_value = 1000 * 10 ** 18
        mock_w3.eth.contract.return_value = mock_contract

        with patch("shared.execution._w3_connect", return_value=mock_w3):
            with patch("shared.execution.Web3") as MockW3Class:
                MockW3Class.to_checksum_address.side_effect = lambda x: x
                ex = ForkExecutor(_make_settings())
                # Re-bind to our mock contract after __init__
                ex._w3 = mock_w3
                bal = ex.balance("USDT")

        assert bal == Decimal("1000")

    def test_fork_balance_bnb_uses_get_balance(self):
        """balance('BNB') calls w3.eth.get_balance (not ERC-20 call)."""
        mock_w3 = _make_mock_w3(chain_id=56, connected=True)
        mock_w3.eth.get_balance.return_value = 1 * 10 ** 18  # 1 BNB

        with patch("shared.execution._w3_connect", return_value=mock_w3):
            with patch("shared.execution.Web3") as MockW3Class:
                MockW3Class.to_checksum_address.side_effect = lambda x: x
                ex = ForkExecutor(_make_settings())
                ex._w3 = mock_w3
                bal = ex.balance("BNB")

        assert bal == Decimal("1")


# ---------------------------------------------------------------------------
# TestTestnetExecutorInit
# ---------------------------------------------------------------------------

class TestTestnetExecutorInit:
    """TestnetExecutor requires TESTNET_PRIVATE_KEY env var."""

    def test_testnet_unavailable_without_key(self, monkeypatch):
        """No TESTNET_PRIVATE_KEY → available=False → _require_available() raises."""
        monkeypatch.delenv("TESTNET_PRIVATE_KEY", raising=False)

        ex = TestnetExecutor(_make_settings())
        assert ex.available is False

        with pytest.raises(ExecutorUnavailableError):
            ex.swap("USDT", "BNB", Decimal("10"))

    def test_testnet_available_with_key(self, monkeypatch):
        """TESTNET_PRIVATE_KEY set + connected w3 with chainId=97 → available=True."""
        monkeypatch.setenv("TESTNET_PRIVATE_KEY", "0x" + "a" * 64)

        mock_w3 = _make_mock_w3(chain_id=97, connected=True)
        with patch("shared.execution._w3_connect", return_value=mock_w3):
            with patch("shared.execution.Web3") as MockW3Class:
                MockW3Class.to_checksum_address.side_effect = lambda x: x
                # w3.eth.account.from_key needs to return an account-like object
                mock_acct = MagicMock()
                mock_acct.address = "0x23D9075802101C1fdA3778656c7d30f53a6809c4"
                mock_w3.eth.account.from_key.return_value = mock_acct
                ex = TestnetExecutor(_make_settings())

        assert ex.available is True

    def test_testnet_swap_unknown_token_returns_dry_run(self, monkeypatch):
        """Token not in testnet list → SwapResult with dry_run=True and error in raw."""
        monkeypatch.setenv("TESTNET_PRIVATE_KEY", "0x" + "a" * 64)

        mock_w3 = _make_mock_w3(chain_id=97, connected=True)
        mock_acct = MagicMock()
        mock_acct.address = "0x23D9075802101C1fdA3778656c7d30f53a6809c4"
        mock_w3.eth.account.from_key.return_value = mock_acct

        with patch("shared.execution._w3_connect", return_value=mock_w3):
            with patch("shared.execution.Web3") as MockW3Class:
                MockW3Class.to_checksum_address.side_effect = lambda x: x
                ex = TestnetExecutor(_make_settings())
                # Use a token clearly not in _TESTNET_TOKENS
                result = ex.swap("FAKETOKEN_XYZ_NOTLISTED", "BNB", Decimal("10"))

        assert result.dry_run is True
        assert "error" in result.raw


# ---------------------------------------------------------------------------
# TestLiveExecutor
# ---------------------------------------------------------------------------

class TestLiveExecutor:
    """LiveExecutor delegates to TwakExecutor with dry_run=False."""

    def test_live_swap_delegates_to_twak(self):
        """swap() calls TwakExecutor.swap(dry_run=False) and returns its result."""
        expected = SwapResult(
            tx_hash="0xabc",
            sell_symbol="USDT",
            buy_symbol="BNB",
            sell_amount=Decimal("100"),
            buy_amount=Decimal("0.17"),
            provider="pancakeswap",
            chain="bsc",
            dry_run=False,
            raw={},
        )
        mock_twak = MagicMock()
        mock_twak.swap.return_value = expected

        ex = LiveExecutor(_make_settings())
        ex._twak = mock_twak

        result = ex.swap("USDT", "BNB", Decimal("100"))
        assert result.tx_hash == "0xabc"
        assert result.dry_run is False

    def test_live_swap_dry_run_is_false(self):
        """The underlying TwakExecutor.swap() must be called with dry_run=False."""
        mock_twak = MagicMock()
        mock_twak.swap.return_value = _fake_swap_result(dry_run=False, tx_hash="0xdef")

        ex = LiveExecutor(_make_settings())
        ex._twak = mock_twak

        ex.swap("USDT", "BNB", Decimal("100"))

        args, kwargs = mock_twak.swap.call_args
        # dry_run=False must appear either as a positional or keyword argument
        dry_run_value = kwargs.get("dry_run", args[4] if len(args) > 4 else None)
        assert dry_run_value is False
