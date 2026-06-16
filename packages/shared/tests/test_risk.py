"""Tests for shared/risk.py — pure deterministic, no network calls."""
import pytest
from decimal import Decimal

from shared.risk import (
    convex_risk_fraction,
    RiskManager,
    RiskConfig,
    RiskDecision,
    Order,
    Decision,
    CONVEX_RISK_ZERO_AT,
    HARD_DRAWDOWN_DQ,
    SOFT_DRAWDOWN_KILL,
)


class TestConvexRiskFraction:
    def test_zero_drawdown_returns_one(self):
        assert convex_risk_fraction(0.0) == 1.0

    def test_at_kill_switch_returns_zero(self):
        assert convex_risk_fraction(CONVEX_RISK_ZERO_AT) == 0.0

    def test_beyond_kill_switch_returns_zero(self):
        assert convex_risk_fraction(0.30) == 0.0
        assert convex_risk_fraction(0.50) == 0.0

    def test_negative_returns_one(self):
        assert convex_risk_fraction(-0.05) == 1.0

    def test_midpoint_is_between_zero_and_one(self):
        mid = CONVEX_RISK_ZERO_AT / 2
        frac = convex_risk_fraction(mid)
        assert 0.0 < frac < 1.0

    def test_monotonically_decreasing(self):
        """Risk fraction should decrease monotonically with drawdown."""
        prev = convex_risk_fraction(0.0)
        for dd in [0.05, 0.10, 0.15, 0.20, 0.25, 0.26]:
            curr = convex_risk_fraction(dd)
            assert curr <= prev, f"Not monotone at dd={dd}"
            prev = curr

    def test_convexity(self):
        """Should be convex: drop accelerates near the kill-switch."""
        drop_early = convex_risk_fraction(0.05) - convex_risk_fraction(0.10)
        drop_late = convex_risk_fraction(0.20) - convex_risk_fraction(0.25)
        # The drop should accelerate (larger drop late)
        assert drop_late > drop_early, "Expected convex shape"


class TestRiskManager:
    def _make_rm(self, **kwargs) -> RiskManager:
        config = RiskConfig(**kwargs)
        rm = RiskManager(config)
        rm.update_nav(current_nav_usd=1000.0)
        return rm

    def test_allow_normal_order(self):
        rm = self._make_rm()
        order = Order(
            sell_symbol="USDT",
            buy_symbol="BNB",
            sell_amount_usd=100.0,
            slippage_pct=1.0,
            current_nav_usd=1000.0,
            peak_nav_usd=1000.0,
        )
        d = rm.check(order)
        assert d.decision == Decision.ALLOW

    def test_deny_hard_dq(self):
        """30% drawdown should deny immediately."""
        rm = RiskManager()
        rm.update_nav(current_nav_usd=700.0, peak_nav_usd=1000.0)
        order = Order(
            sell_symbol="USDT",
            buy_symbol="BNB",
            sell_amount_usd=10.0,
            current_nav_usd=700.0,
            peak_nav_usd=1000.0,
        )
        d = rm.check(order)
        assert d.decision == Decision.DENY
        assert "DQ" in d.reason.upper() or "drawdown" in d.reason.lower()

    def test_deny_kill_switch(self):
        """26% drawdown hits the kill switch."""
        rm = RiskManager()
        rm.update_nav(current_nav_usd=740.0, peak_nav_usd=1000.0)
        order = Order(
            sell_symbol="USDT",
            buy_symbol="BNB",
            sell_amount_usd=10.0,
            current_nav_usd=740.0,
            peak_nav_usd=1000.0,
        )
        d = rm.check(order)
        assert d.decision == Decision.DENY

    def test_deny_slippage_too_high(self):
        rm = self._make_rm()
        order = Order(
            sell_symbol="USDT",
            buy_symbol="BNB",
            sell_amount_usd=100.0,
            slippage_pct=5.0,  # above 3% cap
            current_nav_usd=1000.0,
        )
        d = rm.check(order)
        assert d.decision == Decision.DENY
        assert "slippage" in d.reason.lower() or "Slippage" in d.reason

    def test_deny_below_floor(self):
        rm = RiskManager()
        rm.update_nav(current_nav_usd=0.50)  # below $1 floor
        order = Order(
            sell_symbol="USDT",
            buy_symbol="BNB",
            sell_amount_usd=0.10,
            current_nav_usd=0.50,
        )
        d = rm.check(order)
        assert d.decision == Decision.DENY

    def test_warn_and_adjust_oversized_order(self):
        rm = self._make_rm(per_trade_cap_fraction=0.10)  # max 10% of NAV
        order = Order(
            sell_symbol="USDT",
            buy_symbol="BNB",
            sell_amount_usd=500.0,  # 50% of NAV — over the 10% cap
            slippage_pct=1.0,
            current_nav_usd=1000.0,
        )
        d = rm.check(order)
        assert d.decision in (Decision.WARN, Decision.DENY)
        if d.decision == Decision.WARN:
            assert d.adjusted_size_usd is not None
            assert d.adjusted_size_usd <= 100.0  # ≤ 10% of NAV

    def test_record_and_mandatory_trade(self):
        rm = self._make_rm()
        assert not rm.mandatory_trade_satisfied()
        rm.record_trade(50.0)
        assert not rm.mandatory_trade_satisfied()  # need 2 (buy+sell)
        rm.record_trade(50.0)
        assert rm.mandatory_trade_satisfied()

    def test_risk_fraction_at_zero_drawdown(self):
        rm = RiskManager()
        rm.update_nav(1000.0)
        assert rm.risk_fraction == 1.0

    def test_status_returns_dict(self):
        rm = self._make_rm()
        s = rm.status()
        assert "current_nav_usd" in s
        assert "drawdown_fraction" in s
        assert "risk_fraction" in s
        assert "mandatory_trade_satisfied" in s
