"""Tests for shared/universe.py — deterministic, no network calls."""
import pytest

from shared.universe import (
    ELIGIBLE,
    ELIGIBLE_RESOLVED,
    UNCONFIRMED,
    is_eligible,
    is_eligible_symbol,
    quote_assets,
    tradeable_symbols,
    address_of,
    symbol_of,
)


class TestUniverse:
    def test_eligible_is_loaded(self):
        assert len(ELIGIBLE) > 0, "universe.json must have at least 1 token"

    def test_eligible_resolved_subset_of_eligible(self):
        assert set(ELIGIBLE_RESOLVED.keys()).issubset(set(ELIGIBLE.keys()))

    def test_all_resolved_have_non_none_address(self):
        for sym, addr in ELIGIBLE_RESOLVED.items():
            assert addr is not None, f"{sym} has null address in ELIGIBLE_RESOLVED"
            assert addr.startswith("0x"), f"{sym} address does not start with 0x"

    def test_unconfirmed_are_null_in_eligible(self):
        for sym in UNCONFIRMED:
            assert ELIGIBLE[sym] is None, (
                f"{sym} listed in UNCONFIRMED but has non-null address"
            )

    def test_usdt_in_universe(self):
        assert "USDT" in ELIGIBLE
        assert ELIGIBLE["USDT"] is not None

    def test_core_tokens_in_universe(self):
        """Core BEP-20 tokens from the 149-token hackathon list must be present."""
        # BTCB was removed from the 149-token eligible list per hackathon brief.
        # Test that the tokens that ARE in the brief are present.
        for sym in ("USDT", "USDC", "ETH", "CAKE", "FDUSD"):
            assert sym in ELIGIBLE, f"{sym} must be in ELIGIBLE universe"

    def test_is_eligible_by_address(self):
        usdt_addr = ELIGIBLE_RESOLVED.get("USDT")
        if usdt_addr:
            assert is_eligible(usdt_addr) is True
            assert is_eligible(usdt_addr.lower()) is True

    def test_is_eligible_unknown_address(self):
        assert is_eligible("0x0000000000000000000000000000000000000001") is False

    def test_is_eligible_symbol(self):
        assert is_eligible_symbol("USDT") is True

    def test_is_eligible_symbol_case_insensitive(self):
        assert is_eligible_symbol("usdt") is True

    def test_is_eligible_symbol_unknown(self):
        assert is_eligible_symbol("FAKECOIN99") is False

    def test_quote_assets_returns_list(self):
        qa = quote_assets()
        assert isinstance(qa, list)
        # Must include at least USDT
        assert "USDT" in qa

    def test_tradeable_symbols_excludes_stables(self):
        tradeable = tradeable_symbols()
        stable_check = {"USDT", "USDC", "FDUSD", "BUSD", "DAI", "USD1"}
        for s in tradeable:
            assert s not in stable_check, f"Stablecoin {s} in tradeable_symbols()"

    def test_tradeable_symbols_excludes_wbnb(self):
        tradeable = tradeable_symbols()
        assert "WBNB" not in tradeable

    def test_address_of_known_symbol(self):
        addr = address_of("USDT")
        assert addr is not None
        assert addr.startswith("0x")

    def test_address_of_case_insensitive(self):
        addr1 = address_of("usdt")
        addr2 = address_of("USDT")
        assert addr1 == addr2

    def test_address_of_unknown(self):
        assert address_of("NOTREAL") is None

    def test_symbol_of_reverse_lookup(self):
        usdt_addr = ELIGIBLE_RESOLVED.get("USDT")
        if usdt_addr:
            sym = symbol_of(usdt_addr)
            assert sym == "USDT"

    def test_symbol_of_lowercase_address(self):
        usdt_addr = ELIGIBLE_RESOLVED.get("USDT")
        if usdt_addr:
            sym = symbol_of(usdt_addr.lower())
            assert sym == "USDT"

    def test_symbol_of_unknown(self):
        assert symbol_of("0x0000000000000000000000000000000000000001") is None
