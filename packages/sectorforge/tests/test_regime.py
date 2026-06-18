"""
Tests for sectorforge.factors.regime
"""
import pytest
from sectorforge.factors.regime import classify_regime, RegimeMode, regime_to_dict


class TestClassifyRegime:
    def test_extreme_greed(self):
        rc = classify_regime(85)
        assert rc.mode == RegimeMode.EXTREME_GREED
        assert rc.size_multiplier < 1.0
        assert rc.rotation_allowed is True

    def test_greed(self):
        rc = classify_regime(70)
        assert rc.mode == RegimeMode.GREED
        assert rc.size_multiplier < 1.0

    def test_neutral(self):
        rc = classify_regime(50)
        assert rc.mode == RegimeMode.NEUTRAL
        assert rc.size_multiplier == pytest.approx(1.0)

    def test_fear(self):
        rc = classify_regime(30)
        assert rc.mode == RegimeMode.FEAR
        assert rc.size_multiplier > 1.0  # slight boost

    def test_extreme_fear(self):
        rc = classify_regime(10)
        assert rc.mode == RegimeMode.EXTREME_FEAR
        assert rc.size_multiplier < 1.0

    def test_boundary_80(self):
        rc = classify_regime(80)
        assert rc.mode == RegimeMode.GREED

    def test_boundary_60(self):
        rc = classify_regime(60)
        assert rc.mode == RegimeMode.NEUTRAL

    def test_boundary_40(self):
        rc = classify_regime(40)
        assert rc.mode == RegimeMode.NEUTRAL

    def test_boundary_20(self):
        rc = classify_regime(20)
        assert rc.mode == RegimeMode.FEAR

    def test_fg_value_preserved(self):
        rc = classify_regime(42)
        assert rc.fg_value == 42

    def test_label_is_string(self):
        for fg in [10, 25, 50, 70, 90]:
            rc = classify_regime(fg)
            assert isinstance(rc.label, str)
            assert len(rc.label) > 0


class TestRegimeToDict:
    def test_returns_dict(self):
        rc = classify_regime(50)
        d  = regime_to_dict(rc)
        assert isinstance(d, dict)

    def test_required_keys(self):
        rc = classify_regime(50)
        d  = regime_to_dict(rc)
        assert "fear_greed_value" in d
        assert "fear_greed_label" in d
        assert "regime_mode"      in d
        assert "size_multiplier"  in d
        assert "rotation_allowed" in d

    def test_values_match_context(self):
        rc = classify_regime(75)
        d  = regime_to_dict(rc)
        assert d["fear_greed_value"] == 75
        assert d["regime_mode"] == RegimeMode.GREED.value
