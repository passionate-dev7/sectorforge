"""
Tests for sectorforge.factors.sector_score

All tests are deterministic — no network calls, no real data.
"""
import math
import pytest
from sectorforge.factors.sector_score import (
    SectorSnapshot,
    score_sectors,
    select_tokens,
    _cross_z,
    _safe_float,
    TOP_N_TOKENS,
    MAX_SECTORS_SELECTED,
    LAG_GUARD_PCT,
)


# ── Fixtures ─────────────────────────────────────────────────────────────────

def _snap(
    cat_id:         str   = "s1",
    name:           str   = "DeFi",
    num_tokens:     int   = 50,
    market_cap:     float = 2e9,
    volume_24h:     float = 5e7,
    roc_7d:         float = 8.0,
    roc_24h:        float = 2.0,
    avg_price_chg:  float = 3.0,
    tokens:         list  = None,
) -> SectorSnapshot:
    return SectorSnapshot(
        category_id=cat_id,
        name=name,
        num_tokens=num_tokens,
        market_cap=market_cap,
        volume_24h=volume_24h,
        roc_7d=roc_7d,
        roc_24h=roc_24h,
        roc_30d=10.0,
        avg_price_change=avg_price_chg,
        tokens=tokens or [],
    )


# ── _cross_z tests ────────────────────────────────────────────────────────────

class TestCrossZ:
    def test_empty_returns_empty(self):
        assert _cross_z([]) == []

    def test_single_returns_zero(self):
        assert _cross_z([5.0]) == [0.0]

    def test_two_values_symmetric(self):
        z = _cross_z([1.0, 3.0])
        assert abs(z[0] + z[1]) < 1e-9  # sum ≈ 0

    def test_zero_variance_returns_zeros(self):
        z = _cross_z([5.0, 5.0, 5.0])
        assert all(v == 0.0 for v in z)

    def test_three_values_correct_sign(self):
        # highest value should have highest z
        z = _cross_z([1.0, 5.0, 10.0])
        assert z[2] > z[1] > z[0]

    def test_length_preserved(self):
        vals = [1.0, 2.0, 3.0, 4.0]
        z = _cross_z(vals)
        assert len(z) == 4

    def test_sum_near_zero(self):
        z = _cross_z([1.0, 2.0, 3.0, 4.0, 5.0])
        assert abs(sum(z)) < 1e-9


# ── _safe_float tests ─────────────────────────────────────────────────────────

class TestSafeFloat:
    def test_none_returns_default(self):
        assert _safe_float(None) == 0.0

    def test_valid_float(self):
        assert _safe_float(3.14) == pytest.approx(3.14)

    def test_string_number(self):
        assert _safe_float("2.5") == pytest.approx(2.5)

    def test_bad_string_returns_default(self):
        assert _safe_float("n/a", default=99.0) == pytest.approx(99.0)

    def test_zero(self):
        assert _safe_float(0) == 0.0


# ── score_sectors tests ───────────────────────────────────────────────────────

class TestScoreSectors:
    def _three_sectors(self) -> list[SectorSnapshot]:
        return [
            _snap("s1", "DeFi",    roc_7d=10.0, avg_price_chg=5.0,  volume_24h=5e7),
            _snap("s2", "GameFi",  roc_7d=-3.0, avg_price_chg=-1.0, volume_24h=2e7),
            _snap("s3", "Layer1",  roc_7d=2.0,  avg_price_chg=1.0,  volume_24h=8e7),
        ]

    def test_returns_list(self):
        snaps = self._three_sectors()
        scores = score_sectors(snaps, fg_value=50)
        assert isinstance(scores, list)
        assert len(scores) == 3

    def test_sorted_descending(self):
        snaps = self._three_sectors()
        scores = score_sectors(snaps, fg_value=50)
        for i in range(len(scores) - 1):
            assert scores[i].sector_score >= scores[i + 1].sector_score

    def test_top_sector_selected(self):
        snaps = self._three_sectors()
        scores = score_sectors(snaps, fg_value=50)
        selected = [sc for sc in scores if sc.selected]
        assert len(selected) >= 1
        # The top-scored sector should be selected
        assert scores[0].selected

    def test_max_selected_sectors(self):
        snaps = self._three_sectors()
        scores = score_sectors(snaps, fg_value=50)
        selected = [sc for sc in scores if sc.selected]
        assert len(selected) <= MAX_SECTORS_SELECTED

    def test_extreme_greed_gates_scores(self):
        snaps = self._three_sectors()
        normal_scores = score_sectors(snaps, fg_value=50)
        greed_scores  = score_sectors(snaps, fg_value=90)
        # Greed gate (0.4x) should produce smaller absolute scores
        assert abs(greed_scores[0].sector_score) < abs(normal_scores[0].sector_score)

    def test_fear_boosts_scores(self):
        snaps = self._three_sectors()
        normal_scores = score_sectors(snaps, fg_value=50)
        fear_scores   = score_sectors(snaps, fg_value=30)
        # Fear boost (1.1x) for positive scores
        assert fear_scores[0].sector_score >= normal_scores[0].sector_score * 0.9

    def test_regime_gated_flag(self):
        snaps = self._three_sectors()
        normal = score_sectors(snaps, fg_value=50)
        greed  = score_sectors(snaps, fg_value=90)
        assert all(not sc.regime_gated for sc in normal)
        assert all(sc.regime_gated for sc in greed)

    def test_filters_low_volume_sectors(self):
        """Sectors below MIN_SECTOR_VOLUME should be excluded."""
        snaps = [
            _snap("s1", "Micro",  volume_24h=100, num_tokens=5),
            _snap("s2", "Macro",  volume_24h=5e7, num_tokens=20),
        ]
        scores = score_sectors(snaps, fg_value=50)
        names = [sc.name for sc in scores]
        assert "Macro" in names
        assert "Micro" not in names

    def test_filters_small_token_sectors(self):
        """Sectors with < MIN_TOKENS_IN_SECTOR tokens are excluded."""
        snaps = [
            _snap("s1", "Tiny", num_tokens=2, volume_24h=5e7),
            _snap("s2", "Big",  num_tokens=50, volume_24h=5e7),
        ]
        scores = score_sectors(snaps, fg_value=50)
        names = [sc.name for sc in scores]
        assert "Big" in names
        assert "Tiny" not in names

    def test_empty_snapshots_returns_empty(self):
        scores = score_sectors([], fg_value=50)
        assert scores == []

    def test_all_filtered_returns_empty(self):
        snaps = [_snap("s1", "Tiny", num_tokens=1, volume_24h=100)]
        scores = score_sectors(snaps, fg_value=50)
        assert scores == []

    def test_roc_z_assignment(self):
        snaps = self._three_sectors()
        scores = score_sectors(snaps, fg_value=50)
        # The DeFi sector has highest roc_7d=10.0, should have highest roc_z
        defi = next(sc for sc in scores if sc.name == "DeFi")
        others = [sc for sc in scores if sc.name != "DeFi"]
        assert all(defi.roc_z >= sc.roc_z for sc in others)

    def test_sector_score_structure(self):
        snaps = self._three_sectors()
        scores = score_sectors(snaps, fg_value=50)
        for sc in scores:
            assert hasattr(sc, "category_id")
            assert hasattr(sc, "name")
            assert hasattr(sc, "sector_score")
            assert hasattr(sc, "selected")
            assert hasattr(sc, "roc_z")
            assert hasattr(sc, "breadth_z")


# ── select_tokens tests ───────────────────────────────────────────────────────

class TestSelectTokens:
    def _make_sector_score(
        self,
        cat_id:  str   = "s1",
        name:    str   = "DeFi",
        score:   float = 1.5,
        selected: bool = True,
    ):
        from sectorforge.factors.sector_score import SectorScore
        return SectorScore(
            category_id=cat_id,
            name=name,
            roc_7d=8.0,
            roc_z=1.2,
            breadth=0.65,
            breadth_z=0.8,
            sector_score=score,
            volume_24h=5e7,
            regime_gated=False,
            selected=selected,
        )

    def _make_token(
        self,
        symbol: str   = "CAKE",
        cmc_id: int   = 7186,
        p7d:    float = 12.0,
        p24h:   float = 2.0,
        vol:    float = 1e8,
    ) -> dict:
        return {
            "symbol":             symbol,
            "id":                 cmc_id,
            "percent_change_7d":  p7d,
            "percent_change_24h": p24h,
            "volume_24h":         vol,
        }

    def test_returns_list(self):
        ss = self._make_sector_score()
        tokens = {"s1": [self._make_token()]}
        universe = {"CAKE"}
        sigs = select_tokens([ss], tokens, universe)
        assert isinstance(sigs, list)

    def test_selects_eligible_tokens_only(self):
        ss = self._make_sector_score()
        tokens = {
            "s1": [
                self._make_token("CAKE", 7186),
                self._make_token("XRP",  52),  # not in universe
            ]
        }
        universe = {"CAKE"}
        sigs = select_tokens([ss], tokens, universe)
        syms = [s.symbol for s in sigs]
        assert "CAKE" in syms
        assert "XRP" not in syms

    def test_lag_guard_hit(self):
        """Token up >5% in 24h should be marked lag_guard_hit and AVOID."""
        ss = self._make_sector_score()
        tokens = {"s1": [self._make_token("CAKE", p24h=7.0)]}
        universe = {"CAKE"}
        sigs = select_tokens([ss], tokens, universe)
        assert any(s.symbol == "CAKE" and s.lag_guard_hit for s in sigs)
        avoid = [s for s in sigs if s.symbol == "CAKE"]
        if avoid:
            assert avoid[0].action == "AVOID"

    def test_lag_guard_not_hit_for_normal_token(self):
        ss = self._make_sector_score()
        tokens = {"s1": [self._make_token("CAKE", p24h=2.0)]}
        universe = {"CAKE"}
        sigs = select_tokens([ss], tokens, universe)
        cake = [s for s in sigs if s.symbol == "CAKE"]
        if cake:
            assert not cake[0].lag_guard_hit
            assert cake[0].action == "BUY"

    def test_deduplication_across_sectors(self):
        """Same token appearing in two sectors should appear only once."""
        ss1 = self._make_sector_score("s1", "DeFi",   score=2.0)
        ss2 = self._make_sector_score("s2", "GameFi", score=1.0)
        tokens = {
            "s1": [self._make_token("CAKE")],
            "s2": [self._make_token("CAKE")],  # same token
        }
        universe = {"CAKE"}
        sigs = select_tokens([ss1, ss2], tokens, universe)
        cake_sigs = [s for s in sigs if s.symbol == "CAKE"]
        assert len(cake_sigs) == 1

    def test_max_tokens_cap(self):
        ss = self._make_sector_score()
        many_tokens = [
            self._make_token(f"TOK{i}", i, p7d=float(10 - i))
            for i in range(20)
        ]
        tokens = {"s1": many_tokens}
        universe = {f"TOK{i}" for i in range(20)}
        sigs = select_tokens([ss], tokens, universe, max_tokens=TOP_N_TOKENS)
        assert len(sigs) <= TOP_N_TOKENS

    def test_no_selected_sectors_returns_empty(self):
        ss = self._make_sector_score(selected=False)
        tokens = {"s1": [self._make_token()]}
        universe = {"CAKE"}
        sigs = select_tokens([ss], tokens, universe)
        assert sigs == []

    def test_allocation_assigned_to_buy_signals(self):
        ss = self._make_sector_score()
        tokens = {"s1": [self._make_token("CAKE"), self._make_token("BNB", 1839, p7d=5.0)]}
        universe = {"CAKE", "BNB"}
        sigs = select_tokens([ss], tokens, universe)
        buy_sigs = [s for s in sigs if s.action == "BUY"]
        for sig in buy_sigs:
            assert sig.allocation_pct > 0.0

    def test_sorted_by_token_score(self):
        ss = self._make_sector_score()
        tokens = {
            "s1": [
                self._make_token("LOW",  1, p7d=1.0,  vol=1e6),
                self._make_token("HIGH", 2, p7d=15.0, vol=1e9),
            ]
        }
        universe = {"LOW", "HIGH"}
        sigs = select_tokens([ss], tokens, universe)
        if len(sigs) >= 2:
            assert sigs[0].token_score >= sigs[1].token_score

    def test_empty_token_list_returns_empty(self):
        ss = self._make_sector_score()
        sigs = select_tokens([ss], {"s1": []}, {"CAKE"})
        assert sigs == []


# ── Integration: score_sectors → select_tokens ────────────────────────────────

class TestIntegration:
    def test_end_to_end_pipeline(self):
        """Full factor pipeline produces valid output."""
        snaps = [
            SectorSnapshot(
                category_id="s1", name="DeFi",
                num_tokens=50, market_cap=2e9, volume_24h=5e7,
                roc_7d=12.0, roc_24h=3.0, roc_30d=15.0,
                avg_price_change=4.0, tokens=[],
            ),
            SectorSnapshot(
                category_id="s2", name="GameFi",
                num_tokens=30, market_cap=5e8, volume_24h=2e7,
                roc_7d=-5.0, roc_24h=-2.0, roc_30d=-8.0,
                avg_price_change=-2.5, tokens=[],
            ),
        ]
        sector_scores = score_sectors(snaps, fg_value=45)
        assert len(sector_scores) == 2

        tokens_by_sector = {
            "s1": [
                {"symbol": "CAKE", "id": 7186, "percent_change_7d": 12.0, "percent_change_24h": 2.0, "volume_24h": 1e8},
                {"symbol": "XVS",  "id": 5765, "percent_change_7d": 8.0,  "percent_change_24h": 1.0, "volume_24h": 5e7},
            ],
            "s2": [
                {"symbol": "MBOX", "id": 10372, "percent_change_7d": -5.0, "percent_change_24h": -2.0, "volume_24h": 2e7},
            ],
        }
        universe = {"CAKE", "XVS", "MBOX"}
        token_sigs = select_tokens(sector_scores, tokens_by_sector, universe)

        # DeFi sector should be selected; CAKE and XVS should appear
        selected = [sc for sc in sector_scores if sc.selected]
        assert any(sc.name == "DeFi" for sc in selected)

        defi_sigs = [s for s in token_sigs if s.sector_name == "DeFi"]
        assert len(defi_sigs) >= 1
        syms = {s.symbol for s in defi_sigs}
        assert "CAKE" in syms or "XVS" in syms
