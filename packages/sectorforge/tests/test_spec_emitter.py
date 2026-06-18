"""
Tests for sectorforge.spec.emitter
"""
import json
import pytest
import jsonschema
from pathlib import Path

from sectorforge.spec.emitter import (
    build_spec,
    _deterministic_rationale,
)
from sectorforge.factors.sector_score import SectorScore, TokenSignal
from sectorforge.factors.regime import classify_regime, RegimeContext

SCHEMA_PATH = Path(__file__).parent.parent / "sectorforge" / "spec" / "schema" / "strategy_spec.json"
with open(SCHEMA_PATH) as f:
    SCHEMA = json.load(f)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _regime(fg: int = 45) -> RegimeContext:
    return classify_regime(fg)


def _sector_score(
    cat_id:   str   = "s1",
    name:     str   = "DeFi",
    score:    float = 1.8,
    selected: bool  = True,
) -> SectorScore:
    return SectorScore(
        category_id=cat_id,
        name=name,
        roc_7d=10.0,
        roc_z=1.2,
        breadth=0.65,
        breadth_z=0.6,
        sector_score=score,
        volume_24h=5e7,
        regime_gated=False,
        selected=selected,
    )


def _token_signal(
    symbol:      str   = "CAKE",
    cmc_id:      int   = 7186,
    sector_name: str   = "DeFi",
    action:      str   = "BUY",
    alloc:       float = 11.0,
    p7d:         float = 12.0,
    p24h:        float = 2.0,
    vol:         float = 1e8,
    score:       float = 8.5,
    lag_hit:     bool  = False,
    confidence:  str   = "HIGH",
) -> TokenSignal:
    return TokenSignal(
        symbol=symbol,
        cmc_id=cmc_id,
        sector_name=sector_name,
        momentum_7d=p7d,
        momentum_24h=p24h,
        volume_24h=vol,
        token_score=score,
        allocation_pct=alloc,
        action=action,
        lag_guard_hit=lag_hit,
        confidence=confidence,
        rationale="",
    )


# ── Schema tests ──────────────────────────────────────────────────────────────

class TestBuildSpec:
    def test_returns_valid_spec(self):
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal()],
            use_llm=False,
        )
        jsonschema.validate(spec, SCHEMA)

    def test_schema_field(self):
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal()],
            use_llm=False,
        )
        assert spec["$schema"] == "sectorforge-strategy-spec-v1"

    def test_generated_at_is_iso(self):
        from datetime import datetime
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal()],
            use_llm=False,
        )
        dt = datetime.fromisoformat(spec["generated_at"])
        assert dt is not None

    def test_regime_in_spec(self):
        spec = build_spec(
            regime=_regime(fg=55),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal()],
            use_llm=False,
        )
        assert spec["regime"]["fear_greed_value"] == 55

    def test_sector_scores_in_spec(self):
        sc = _sector_score(name="GameFi", score=2.1)
        spec = build_spec(
            regime=_regime(),
            sector_scores=[sc],
            token_signals=[],
            use_llm=False,
        )
        assert len(spec["sector_scores"]) == 1
        assert spec["sector_scores"][0]["name"] == "GameFi"

    def test_token_signals_in_spec(self):
        sig = _token_signal(symbol="XVS")
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[sig],
            use_llm=False,
        )
        assert len(spec["token_signals"]) == 1
        assert spec["token_signals"][0]["symbol"] == "XVS"

    def test_portfolio_targets_present(self):
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal()],
            use_llm=False,
        )
        pt = spec["portfolio_targets"]
        assert pt["max_positions"] == 6
        assert pt["max_total_deployed_pct"] == pytest.approx(70.0)
        assert pt["cash_reserve_pct"] == pytest.approx(30.0)

    def test_active_signal_count(self):
        sigs = [
            _token_signal("CAKE", action="BUY"),
            _token_signal("XVS", cmc_id=5765, action="AVOID"),
        ]
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=sigs,
            use_llm=False,
        )
        assert spec["portfolio_targets"]["active_signal_count"] == 1

    def test_exit_rules_match_prd(self):
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal()],
            use_llm=False,
        )
        for sig in spec["token_signals"]:
            assert sig["exit"]["take_profit_pct"] == pytest.approx(12.0)
            assert sig["exit"]["stop_loss_pct"]   == pytest.approx(-11.0)
            assert sig["exit"]["max_hold_hours"]  == 96

    def test_entry_action_matches_token_action(self):
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal(action="BUY")],
            use_llm=False,
        )
        assert spec["token_signals"][0]["entry"]["action"] == "BUY"

    def test_entry_avoid(self):
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal(action="AVOID", lag_hit=True)],
            use_llm=False,
        )
        assert spec["token_signals"][0]["entry"]["action"] == "AVOID"

    def test_backtest_reference_included(self):
        ref = {
            "strategy_id":          "sectorforge-v1",
            "oos_sharpe":           1.2,
            "oos_cagr_pct":         38.5,
            "oos_max_dd_pct":       -9.5,
            "oos_hit_rate_pct":     54.0,
            "walk_forward_periods": 20,
            "backtest_report_path": "reports/walk_forward_report.json",
        }
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal()],
            backtest_ref=ref,
            use_llm=False,
        )
        assert "backtest_reference" in spec
        assert spec["backtest_reference"]["oos_sharpe"] == pytest.approx(1.2)

    def test_empty_signals_valid_spec(self):
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[],
            use_llm=False,
        )
        jsonschema.validate(spec, SCHEMA)
        assert spec["token_signals"] == []

    def test_empty_sectors_valid_spec(self):
        spec = build_spec(
            regime=_regime(),
            sector_scores=[],
            token_signals=[],
            use_llm=False,
        )
        jsonschema.validate(spec, SCHEMA)
        assert spec["sector_scores"] == []

    def test_rationale_is_string(self):
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal()],
            use_llm=False,
        )
        for sig in spec["token_signals"]:
            assert isinstance(sig["rationale"], str)
            assert len(sig["rationale"]) > 5

    def test_allocation_in_entry(self):
        spec = build_spec(
            regime=_regime(),
            sector_scores=[_sector_score()],
            token_signals=[_token_signal(alloc=11.67)],
            use_llm=False,
        )
        entry_alloc = spec["token_signals"][0]["entry"]["suggested_allocation_pct"]
        assert 0 <= entry_alloc <= 70.0


# ── Deterministic rationale tests ─────────────────────────────────────────────

class TestDeterministicRationale:
    def test_buy_rationale_mentions_sector(self):
        sig = _token_signal("CAKE", action="BUY")
        r = _deterministic_rationale(sig, sector_score=1.8, fg_value=45)
        assert "DeFi" in r or "sector" in r.lower() or "CAKE" in r

    def test_lag_guard_rationale_mentions_lag(self):
        sig = _token_signal("BNB", action="AVOID", lag_hit=True, p24h=7.0)
        r = _deterministic_rationale(sig, sector_score=1.5, fg_value=50)
        assert "lag" in r.lower() or "already" in r.lower()

    def test_avoid_rationale_is_string(self):
        sig = _token_signal("XVS", action="AVOID", lag_hit=False, p7d=-3.0, score=-2.0)
        r = _deterministic_rationale(sig, sector_score=0.8, fg_value=50)
        assert isinstance(r, str)
        assert len(r) > 10

    def test_fg_value_in_rationale(self):
        sig = _token_signal("CAKE", action="BUY")
        r = _deterministic_rationale(sig, sector_score=1.8, fg_value=37)
        assert "37" in r
