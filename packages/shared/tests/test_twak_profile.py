"""
Tests for TwakExecutor profile support (shared/twak.py).

Verifies that:
- profile=None leaves HOME unchanged (backward-compat)
- profile="main" sets HOME=/Users/kamal/twak-profiles/main in subprocess env
- profile="sk" sets HOME=/Users/kamal/twak-profiles/sk
- profile="aarav" sets HOME=/Users/kamal/twak-profiles/aarav
- Per-profile wallet passwords (TWAK_WALLET_PASSWORD_<PROFILE>) are injected
  as TWAK_WALLET_PASSWORD in the subprocess env.
- All existing TwakExecutor methods still work (pass-through to _run).

No actual twak subprocess is invoked — we test the env construction only.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional
from unittest.mock import MagicMock, patch

import pytest

from shared.config import Settings
from shared.twak import TwakExecutor


def _make_settings(**overrides) -> Settings:
    """Create a minimal Settings for testing (no real creds needed)."""
    base = dict(
        cmc_api_key="test_cmc",
        twak_access_id="test_id",
        twak_secret="test_secret",
        twak_config_path=None,
        bsc_rpc_url="https://bsc-dataseed.bnbchain.org",
        agent_wallet_address="0x0000000000000000000000000000000000000000",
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


class TestTwakProfileEnvInjection:
    """Tests that _env() builds the correct subprocess environment."""

    def test_no_profile_home_unchanged(self, monkeypatch):
        """When profile=None, HOME is NOT overridden."""
        monkeypatch.setenv("HOME", "/home/testuser")
        executor = TwakExecutor(_make_settings())
        env = executor._env()
        assert env["HOME"] == "/home/testuser"

    def test_profile_main_sets_home(self, monkeypatch):
        monkeypatch.setenv("HOME", "/home/testuser")
        executor = TwakExecutor(_make_settings(), profile="main")
        env = executor._env()
        assert env["HOME"] == "/Users/kamal/twak-profiles/main"

    def test_profile_sk_sets_home(self, monkeypatch):
        monkeypatch.setenv("HOME", "/home/testuser")
        executor = TwakExecutor(_make_settings(), profile="sk")
        env = executor._env()
        assert env["HOME"] == "/Users/kamal/twak-profiles/sk"

    def test_profile_aarav_sets_home(self, monkeypatch):
        monkeypatch.setenv("HOME", "/home/testuser")
        executor = TwakExecutor(_make_settings(), profile="aarav")
        env = executor._env()
        assert env["HOME"] == "/Users/kamal/twak-profiles/aarav"

    def test_profile_home_path_template(self, monkeypatch):
        """Unknown profiles still get the correct path pattern."""
        monkeypatch.setenv("HOME", "/home/testuser")
        executor = TwakExecutor(_make_settings(), profile="custom")
        env = executor._env()
        assert env["HOME"] == "/Users/kamal/twak-profiles/custom"

    def test_no_profile_no_wallet_password_override(self, monkeypatch):
        """Without a profile, TWAK_WALLET_PASSWORD is not set from per-profile var."""
        monkeypatch.delenv("TWAK_WALLET_PASSWORD", raising=False)
        monkeypatch.delenv("TWAK_WALLET_PASSWORD_MAIN", raising=False)
        executor = TwakExecutor(_make_settings())
        env = executor._env()
        assert "TWAK_WALLET_PASSWORD" not in env or env.get("TWAK_WALLET_PASSWORD", "") == ""

    def test_profile_wallet_password_injected(self, monkeypatch):
        """TWAK_WALLET_PASSWORD_MAIN is surfaced as TWAK_WALLET_PASSWORD in subprocess env."""
        monkeypatch.setenv("TWAK_WALLET_PASSWORD_MAIN", "supersecret")
        monkeypatch.delenv("TWAK_WALLET_PASSWORD", raising=False)
        executor = TwakExecutor(_make_settings(), profile="main")
        env = executor._env()
        assert env.get("TWAK_WALLET_PASSWORD") == "supersecret"

    def test_profile_sk_wallet_password_injected(self, monkeypatch):
        monkeypatch.setenv("TWAK_WALLET_PASSWORD_SK", "skpassword")
        monkeypatch.delenv("TWAK_WALLET_PASSWORD", raising=False)
        executor = TwakExecutor(_make_settings(), profile="sk")
        env = executor._env()
        assert env.get("TWAK_WALLET_PASSWORD") == "skpassword"

    def test_profile_aarav_wallet_password_injected(self, monkeypatch):
        monkeypatch.setenv("TWAK_WALLET_PASSWORD_AARAV", "aaravpw")
        monkeypatch.delenv("TWAK_WALLET_PASSWORD", raising=False)
        executor = TwakExecutor(_make_settings(), profile="aarav")
        env = executor._env()
        assert env.get("TWAK_WALLET_PASSWORD") == "aaravpw"

    def test_profile_no_password_set_no_override(self, monkeypatch):
        """If TWAK_WALLET_PASSWORD_<PROFILE> is not set, no override happens."""
        monkeypatch.delenv("TWAK_WALLET_PASSWORD_MAIN", raising=False)
        monkeypatch.delenv("TWAK_WALLET_PASSWORD", raising=False)
        executor = TwakExecutor(_make_settings(), profile="main")
        env = executor._env()
        # Should not have a TWAK_WALLET_PASSWORD key set to a real value
        assert not env.get("TWAK_WALLET_PASSWORD")

    def test_settings_wallet_password_used_as_fallback(self, monkeypatch):
        """Per-profile password from Settings.twak_wallet_password_main is used if env var missing."""
        monkeypatch.delenv("TWAK_WALLET_PASSWORD_MAIN", raising=False)
        monkeypatch.delenv("TWAK_WALLET_PASSWORD", raising=False)
        settings = _make_settings(twak_wallet_password_main="from_settings")
        executor = TwakExecutor(settings, profile="main")
        env = executor._env()
        assert env.get("TWAK_WALLET_PASSWORD") == "from_settings"

    def test_path_contains_node_bin(self, monkeypatch):
        """Profile env still has the correct Node.js PATH."""
        executor = TwakExecutor(_make_settings(), profile="main")
        env = executor._env()
        assert "/Users/kamal/.nvm/versions/node/v23.10.0/bin" in env["PATH"]

    def test_funcnest_set(self, monkeypatch):
        executor = TwakExecutor(_make_settings(), profile="sk")
        env = executor._env()
        assert env.get("FUNCNEST") == "2"


class TestTwakExecutorProfileAttribute:
    """Tests for the profile attribute on TwakExecutor."""

    def test_no_profile_attribute_is_none(self):
        executor = TwakExecutor(_make_settings())
        assert executor.profile is None

    def test_profile_stored(self):
        executor = TwakExecutor(_make_settings(), profile="main")
        assert executor.profile == "main"

    def test_profile_sk_stored(self):
        executor = TwakExecutor(_make_settings(), profile="sk")
        assert executor.profile == "sk"


class TestTwakRunDelegation:
    """Verify that TwakExecutor._run passes the profile env to _run_twak."""

    def test_run_passes_profile_env(self, monkeypatch):
        """_run() calls _run_twak with the profile env, not the global env."""
        captured = {}

        def fake_run_twak(args, timeout=30, env=None):
            captured["env"] = env
            return {"price": "42.0"}

        monkeypatch.setenv("HOME", "/home/original")
        import shared.twak as twak_module
        monkeypatch.setattr(twak_module, "_run_twak", fake_run_twak)
        # Also patch _find_twak to avoid needing the binary
        monkeypatch.setattr(twak_module, "_find_twak", lambda: "/fake/twak")

        executor = TwakExecutor(_make_settings(), profile="main")
        executor._run(["price", "BNB", "--chain", "bsc"])

        assert captured["env"] is not None
        assert captured["env"]["HOME"] == "/Users/kamal/twak-profiles/main"

    def test_no_profile_run_passes_default_env(self, monkeypatch):
        captured = {}

        def fake_run_twak(args, timeout=30, env=None):
            captured["env"] = env
            return {}

        monkeypatch.setenv("HOME", "/home/original")
        import shared.twak as twak_module
        monkeypatch.setattr(twak_module, "_run_twak", fake_run_twak)
        monkeypatch.setattr(twak_module, "_find_twak", lambda: "/fake/twak")

        executor = TwakExecutor(_make_settings())
        executor._run(["price", "BNB"])

        # With no profile, HOME should not be overridden
        assert captured["env"]["HOME"] == "/home/original"


class TestConfigProfilePasswords:
    """Tests for per-profile password fields in Settings."""

    def test_settings_has_profile_password_fields(self):
        s = _make_settings()
        assert hasattr(s, "twak_wallet_password_main")
        assert hasattr(s, "twak_wallet_password_sk")
        assert hasattr(s, "twak_wallet_password_aarav")

    def test_settings_profile_passwords_default_none(self):
        s = _make_settings()
        assert s.twak_wallet_password_main is None
        assert s.twak_wallet_password_sk is None
        assert s.twak_wallet_password_aarav is None

    def test_settings_profile_passwords_set(self):
        s = _make_settings(
            twak_wallet_password_main="pw1",
            twak_wallet_password_sk="pw2",
            twak_wallet_password_aarav="pw3",
        )
        assert s.twak_wallet_password_main == "pw1"
        assert s.twak_wallet_password_sk == "pw2"
        assert s.twak_wallet_password_aarav == "pw3"

    def test_load_env_reads_profile_passwords(self, monkeypatch, tmp_path):
        """load_env() reads TWAK_WALLET_PASSWORD_* from env."""
        from shared.config import load_env

        # Write a minimal .env file
        env_file = tmp_path / ".env"
        env_file.write_text(
            "CMC_API_KEY=test_key\n"
            "TWAK_WALLET_PASSWORD_MAIN=mainpw\n"
            "TWAK_WALLET_PASSWORD_SK=skpw\n"
            "TWAK_WALLET_PASSWORD_AARAV=aaravpw\n"
        )
        # Ensure env vars are set
        monkeypatch.setenv("CMC_API_KEY", "test_key")
        monkeypatch.setenv("TWAK_WALLET_PASSWORD_MAIN", "mainpw")
        monkeypatch.setenv("TWAK_WALLET_PASSWORD_SK", "skpw")
        monkeypatch.setenv("TWAK_WALLET_PASSWORD_AARAV", "aaravpw")

        settings = load_env(env_file)
        assert settings.twak_wallet_password_main == "mainpw"
        assert settings.twak_wallet_password_sk == "skpw"
        assert settings.twak_wallet_password_aarav == "aaravpw"
