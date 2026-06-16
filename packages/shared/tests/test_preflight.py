"""
Tests for shared/preflight.py — pre-flight gate for Track-1 agents.

All tests are fully offline. No real network calls, no TWAK subprocess,
no Anvil. Mocking at the requests / web3 / TwakExecutor boundaries.
"""
from __future__ import annotations

import os
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from shared.config import Settings
from shared.preflight import (
    PreflightCheck,
    PreflightReport,
    PreflightStatus,
    _build_report,
    _worst,
    preflight,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_settings(**overrides) -> Settings:
    base = dict(
        cmc_api_key="test",
        twak_access_id="tid",
        twak_secret="tsec",
        twak_config_path=None,
        bsc_rpc_url="http://bsc-mock:8545",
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


TEST_ADDR = "0x23D9075802101C1fdA3778656c7d30f53a6809c4"


def _mock_w3(balance_wei: int = int(0.1e18), token_balance: int = int(1000e18)):
    """Return a mock web3 instance with configured balances."""
    mock_w3 = MagicMock()
    mock_w3.eth.get_balance.return_value = balance_wei
    # mock balanceOf contract call
    mock_contract = MagicMock()
    mock_contract.functions.balanceOf.return_value.call.return_value = token_balance
    mock_w3.eth.contract.return_value = mock_contract
    return mock_w3


# ---------------------------------------------------------------------------
# TestPreflightStatusEnum
# ---------------------------------------------------------------------------

class TestPreflightStatusEnum:
    def test_pass_value(self):
        assert PreflightStatus.PASS.value == "PASS"

    def test_block_value(self):
        assert PreflightStatus.BLOCK.value == "BLOCK"

    def test_warn_value(self):
        assert PreflightStatus.WARN.value == "WARN"


# ---------------------------------------------------------------------------
# TestPreflightReport
# ---------------------------------------------------------------------------

class TestPreflightReport:
    def _make_report(self, *statuses: PreflightStatus, mode="live") -> PreflightReport:
        checks = [
            PreflightCheck(name=f"check_{i}", status=s, detail=f"detail {i}")
            for i, s in enumerate(statuses)
        ]
        overall = _worst(*statuses) if statuses else PreflightStatus.PASS
        return PreflightReport(mode=mode, address=TEST_ADDR, overall=overall, checks=checks)

    def test_is_blocked_true_when_block(self):
        report = self._make_report(PreflightStatus.BLOCK)
        assert report.is_blocked() is True

    def test_is_blocked_false_when_pass(self):
        report = self._make_report(PreflightStatus.PASS)
        assert report.is_blocked() is False

    def test_is_blocked_false_when_warn(self):
        report = self._make_report(PreflightStatus.WARN)
        assert report.is_blocked() is False

    def test_overall_worst_when_mixed(self):
        report = self._make_report(
            PreflightStatus.PASS, PreflightStatus.WARN, PreflightStatus.BLOCK
        )
        assert report.overall == PreflightStatus.BLOCK

    def test_summary_contains_address_prefix(self):
        report = self._make_report(PreflightStatus.PASS)
        s = report.summary()
        assert "0x23D907" in s

    def test_summary_nonempty(self):
        report = self._make_report(PreflightStatus.PASS)
        assert len(report.summary()) > 0

    def test_summary_contains_mode(self):
        report = self._make_report(PreflightStatus.PASS, mode="fork")
        assert "fork" in report.summary()

    def test_summary_contains_overall_status(self):
        report = self._make_report(PreflightStatus.BLOCK)
        assert "BLOCK" in report.summary()

    def test_checks_list_populated(self):
        report = self._make_report(PreflightStatus.PASS, PreflightStatus.WARN)
        assert len(report.checks) == 2


# ---------------------------------------------------------------------------
# TestWorst
# ---------------------------------------------------------------------------

class TestWorstHelper:
    def test_pass_and_pass_is_pass(self):
        assert _worst(PreflightStatus.PASS, PreflightStatus.PASS) == PreflightStatus.PASS

    def test_pass_and_warn_is_warn(self):
        assert _worst(PreflightStatus.PASS, PreflightStatus.WARN) == PreflightStatus.WARN

    def test_warn_and_block_is_block(self):
        assert _worst(PreflightStatus.WARN, PreflightStatus.BLOCK) == PreflightStatus.BLOCK

    def test_all_three_is_block(self):
        assert _worst(PreflightStatus.PASS, PreflightStatus.WARN, PreflightStatus.BLOCK) == PreflightStatus.BLOCK

    def test_single_pass(self):
        assert _worst(PreflightStatus.PASS) == PreflightStatus.PASS


# ---------------------------------------------------------------------------
# TestPreflightLiveMode
# ---------------------------------------------------------------------------

class TestPreflightLiveMode:
    """preflight("live", ...) with mocked web3 and TwakExecutor."""

    def _run_live(
        self,
        monkeypatch,
        balance_wei: int = int(0.1e18),
        token_balance: int = int(1000e18),
        compete_status: dict | Exception = {"registered": True, "status": "registered"},
    ) -> PreflightReport:
        mock_w3 = _mock_w3(balance_wei=balance_wei, token_balance=token_balance)

        def fake_compete_status(self_inner):
            if isinstance(compete_status, Exception):
                raise compete_status
            return compete_status

        with (
            patch("shared.preflight.Web3", autospec=False) as MockWeb3,
            patch("shared.twak.TwakExecutor") as MockTwak,
        ):
            # Web3 constructor returns mock_w3
            MockWeb3.return_value = mock_w3
            MockWeb3.to_checksum_address = lambda a: a  # passthrough
            MockWeb3.HTTPProvider = MagicMock()

            # TwakExecutor.compete_status returns configured value
            mock_executor = MagicMock()
            if isinstance(compete_status, Exception):
                mock_executor.compete_status.side_effect = compete_status
            else:
                mock_executor.compete_status.return_value = compete_status
            MockTwak.return_value = mock_executor

            return preflight("live", TEST_ADDR, _make_settings())

    def test_live_preflight_pass_all_green(self, monkeypatch):
        report = self._run_live(monkeypatch)
        assert report.overall == PreflightStatus.PASS

    def test_live_preflight_blocks_on_low_gas(self, monkeypatch):
        # 0.001 BNB < 0.01 minimum
        report = self._run_live(monkeypatch, balance_wei=int(0.001e18))
        assert report.is_blocked()
        gas_check = next(c for c in report.checks if c.name == "gas_balance")
        assert gas_check.status == PreflightStatus.BLOCK

    def test_live_preflight_blocks_on_zero_gas(self, monkeypatch):
        report = self._run_live(monkeypatch, balance_wei=0)
        assert report.is_blocked()

    def test_live_preflight_blocks_on_no_tokens(self, monkeypatch):
        report = self._run_live(monkeypatch, token_balance=0)
        assert report.is_blocked()
        tok_check = next(c for c in report.checks if c.name == "token_balance")
        assert tok_check.status == PreflightStatus.BLOCK

    def test_live_preflight_warns_on_registration_error(self, monkeypatch):
        report = self._run_live(
            monkeypatch,
            compete_status=RuntimeError("TWAK 403"),
        )
        reg_check = next(c for c in report.checks if "registration" in c.name)
        assert reg_check.status == PreflightStatus.WARN

    def test_live_preflight_blocks_on_not_registered(self, monkeypatch):
        report = self._run_live(
            monkeypatch,
            compete_status={"registered": False, "status": "not_registered"},
        )
        reg_check = next(c for c in report.checks if "registration" in c.name)
        assert reg_check.status == PreflightStatus.BLOCK
        assert report.is_blocked()

    def test_live_preflight_pass_when_registered_true(self, monkeypatch):
        report = self._run_live(
            monkeypatch,
            compete_status={"registered": True, "status": "active"},
        )
        reg_check = next(c for c in report.checks if "registration" in c.name)
        assert reg_check.status == PreflightStatus.PASS

    def test_live_mode_report_address_set(self, monkeypatch):
        report = self._run_live(monkeypatch)
        assert report.address == TEST_ADDR

    def test_live_mode_mode_field(self, monkeypatch):
        report = self._run_live(monkeypatch)
        assert report.mode == "live"


# ---------------------------------------------------------------------------
# TestPreflightForkMode
# ---------------------------------------------------------------------------

class TestPreflightForkMode:
    """preflight("fork", ...) — mocks the requests.post call to anvil."""

    def _run_fork(
        self,
        monkeypatch,
        chain_id_hex: str = "0x38",   # 56 = BSC mainnet
        bnb_balance_wei: int = int(0.5e18),
        token_balance: int = int(1000e18),
        connection_error: bool = False,
    ) -> PreflightReport:
        import requests

        mock_response = MagicMock()
        mock_response.json.return_value = {"result": chain_id_hex}
        mock_response.raise_for_status = MagicMock()

        mock_w3 = _mock_w3(balance_wei=bnb_balance_wei, token_balance=token_balance)

        with (
            patch("shared.preflight.requests.post") as mock_post,
            patch("shared.preflight.Web3") as MockWeb3,
        ):
            if connection_error:
                mock_post.side_effect = requests.exceptions.ConnectionError("refused")
            else:
                mock_post.return_value = mock_response

            MockWeb3.return_value = mock_w3
            MockWeb3.to_checksum_address = lambda a: a
            MockWeb3.HTTPProvider = MagicMock()

            return preflight("fork", TEST_ADDR, _make_settings())

    def test_fork_preflight_pass_when_all_good(self, monkeypatch):
        report = self._run_fork(monkeypatch)
        assert report.mode == "fork"
        # Should be PASS or at most WARN (not BLOCK) when anvil is up + funded
        assert report.overall != PreflightStatus.BLOCK

    def test_fork_preflight_blocks_when_anvil_unreachable(self, monkeypatch):
        report = self._run_fork(monkeypatch, connection_error=True)
        assert report.is_blocked()
        anvil_check = next(c for c in report.checks if c.name == "anvil_reachable")
        assert anvil_check.status == PreflightStatus.BLOCK

    def test_fork_preflight_warns_on_wrong_chain_id(self, monkeypatch):
        # chainId 1 = Ethereum mainnet, not BSC
        report = self._run_fork(monkeypatch, chain_id_hex="0x1")
        chain_check = next(c for c in report.checks if "chain_id" in c.name)
        assert chain_check.status == PreflightStatus.WARN

    def test_fork_preflight_warns_on_no_bnb(self, monkeypatch):
        report = self._run_fork(monkeypatch, bnb_balance_wei=0)
        bnb_check = next(c for c in report.checks if "bnb_balance" in c.name)
        assert bnb_check.status == PreflightStatus.WARN

    def test_fork_preflight_helpful_detail_on_no_token(self, monkeypatch):
        report = self._run_fork(monkeypatch, token_balance=0)
        tok_check = next(c for c in report.checks if "token_balance" in c.name)
        # Should be WARN (downgraded from BLOCK for fork mode) with fork-fund.sh hint
        assert tok_check.status == PreflightStatus.WARN
        assert "fork-fund.sh" in tok_check.detail

    def test_fork_only_blocks_on_anvil_down_not_missing_token(self, monkeypatch):
        """Missing token on fork is WARN, not BLOCK — user can fund locally."""
        report = self._run_fork(monkeypatch, token_balance=0)
        assert not report.is_blocked()

    def test_fork_preflight_has_anvil_check(self, monkeypatch):
        report = self._run_fork(monkeypatch)
        names = [c.name for c in report.checks]
        assert "anvil_reachable" in names


# ---------------------------------------------------------------------------
# TestPreflightTestnetMode
# ---------------------------------------------------------------------------

class TestPreflightTestnetMode:
    def _run_testnet(
        self,
        monkeypatch,
        has_key: bool = True,
        chain_id_hex: str = "0x61",  # 97 = BSC testnet
        connection_error: bool = False,
        token_balance: int = int(100e18),
    ) -> PreflightReport:
        import requests

        if has_key:
            monkeypatch.setenv("TESTNET_PRIVATE_KEY", "0x" + "a" * 64)
        else:
            monkeypatch.delenv("TESTNET_PRIVATE_KEY", raising=False)

        mock_response = MagicMock()
        mock_response.json.return_value = {"result": chain_id_hex}
        mock_response.raise_for_status = MagicMock()

        mock_w3 = _mock_w3(token_balance=token_balance)

        with (
            patch("shared.preflight.requests.post") as mock_post,
            patch("shared.preflight.Web3") as MockWeb3,
        ):
            if connection_error:
                mock_post.side_effect = requests.exceptions.ConnectionError("refused")
            else:
                mock_post.return_value = mock_response

            MockWeb3.return_value = mock_w3
            MockWeb3.to_checksum_address = lambda a: a
            MockWeb3.HTTPProvider = MagicMock()

            return preflight("testnet", TEST_ADDR, _make_settings())

    def test_testnet_blocks_without_private_key(self, monkeypatch):
        report = self._run_testnet(monkeypatch, has_key=False)
        assert report.is_blocked()
        key_check = next(c for c in report.checks if "private_key" in c.name)
        assert key_check.status == PreflightStatus.BLOCK

    def test_testnet_blocks_when_rpc_unreachable(self, monkeypatch):
        report = self._run_testnet(monkeypatch, connection_error=True)
        assert report.is_blocked()
        rpc_check = next(c for c in report.checks if "rpc" in c.name)
        assert rpc_check.status == PreflightStatus.BLOCK

    def test_testnet_pass_with_key_and_reachable(self, monkeypatch):
        report = self._run_testnet(monkeypatch, has_key=True)
        # Should not BLOCK when key is set + RPC responds
        key_check = next(c for c in report.checks if "private_key" in c.name)
        assert key_check.status == PreflightStatus.PASS

    def test_testnet_warns_on_wrong_chain_id(self, monkeypatch):
        report = self._run_testnet(monkeypatch, chain_id_hex="0x38")  # 56 = mainnet, wrong
        chain_check = next(c for c in report.checks if "chain_id" in c.name)
        assert chain_check.status == PreflightStatus.WARN

    def test_testnet_mode_field(self, monkeypatch):
        report = self._run_testnet(monkeypatch)
        assert report.mode == "testnet"


# ---------------------------------------------------------------------------
# TestPreflightUnknownMode
# ---------------------------------------------------------------------------

class TestPreflightUnknownMode:
    def test_unknown_mode_blocks(self):
        report = preflight("bogus", TEST_ADDR, _make_settings())
        assert report.is_blocked()

    def test_unknown_mode_detail_mentions_valid_modes(self):
        report = preflight("bogus", TEST_ADDR, _make_settings())
        detail = report.checks[0].detail
        assert "live" in detail or "fork" in detail or "testnet" in detail


# ---------------------------------------------------------------------------
# TestPreflightPaperMode
# ---------------------------------------------------------------------------

class TestPreflightPaperMode:
    """paper mode runs the same checks as live (gas + tokens + registration)."""

    def test_paper_mode_runs_same_checks_as_live(self, monkeypatch):
        mock_w3 = _mock_w3()
        with (
            patch("shared.preflight.Web3") as MockWeb3,
            patch("shared.twak.TwakExecutor") as MockTwak,
        ):
            MockWeb3.return_value = mock_w3
            MockWeb3.to_checksum_address = lambda a: a
            MockWeb3.HTTPProvider = MagicMock()
            mock_executor = MagicMock()
            mock_executor.compete_status.return_value = {"registered": True}
            MockTwak.return_value = mock_executor

            report = preflight("paper", TEST_ADDR, _make_settings())

        assert report.mode == "paper"
        names = {c.name for c in report.checks}
        assert "gas_balance" in names
        assert "token_balance" in names
