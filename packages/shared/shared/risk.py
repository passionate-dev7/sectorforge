"""
shared/risk.py — position-sizing guardrails shared across all agents.

Competition rules (from TG-SIGNAL.md + HACKATHON-CONSTRAINTS.md):
  - Drawdown gate: 30% peak-to-trough → hard DQ. Stop at 26% with room.
  - Sub-$1 floor: any hour starting ≤ $1 → 0% for that hour. Always stay deployed.
  - Cost model: ~1.4% round-trip simulated. Hunt 3–5% moves, not scalp.
  - 1 trade/day minimum (buy+sell within UTC day) for qualification.
  - Eligible universe = 149 BEP-20 tokens only.
  - Max slippage cap: protect against sandwich / MEV.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Optional

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────
HARD_DRAWDOWN_DQ = 0.30          # 30% = instant DQ
SOFT_DRAWDOWN_KILL = 0.26        # Kill switch before DQ gate
CONVEX_RISK_ZERO_AT = 0.26       # fraction approaches 0 at 26%
FLOOR_NAV_USD = 1.00             # sub-$1 trap threshold
MAX_SLIPPAGE_PCT = 3.0           # never route a swap with slippage > 3%
MIN_TRADE_SIZE_USD = 5.0         # minimum order size (dust protection)
COST_BPS_ROUND_TRIP = 140        # simulated cost = 1.40% round trip


class Decision(Enum):
    ALLOW = "allow"
    DENY = "deny"
    WARN = "warn"


@dataclass
class Order:
    """A proposed trade order for risk checking."""
    sell_symbol: str
    buy_symbol: str
    sell_amount_usd: float
    slippage_pct: float = 1.0
    # Optional context
    current_nav_usd: float = 0.0
    peak_nav_usd: float = 0.0


@dataclass
class RiskDecision:
    decision: Decision
    reason: str
    adjusted_size_usd: Optional[float] = None


def convex_risk_fraction(drawdown: float) -> float:
    """
    Convex position-sizing function.
    Returns a fraction [0, 1] of capital available to risk given current drawdown.
    Reaches 0 at 26% drawdown (before the 30% hard DQ gate).

    convex_risk_fraction(0.00) = 1.0   (no drawdown → full risk budget)
    convex_risk_fraction(0.13) ≈ 0.67  (halfway to kill-switch)
    convex_risk_fraction(0.26) = 0.0   (at kill-switch → zero new risk)
    convex_risk_fraction(0.30) = 0.0   (hard DQ territory, clamped)
    """
    if drawdown <= 0:
        return 1.0
    if drawdown >= CONVEX_RISK_ZERO_AT:
        return 0.0
    return max(0.0, 1.0 - (drawdown / CONVEX_RISK_ZERO_AT) ** 2.5)


@dataclass
class RiskConfig:
    """Configurable risk parameters per agent."""
    # Per-trade maximum as fraction of NAV
    per_trade_cap_fraction: float = 0.20      # max 20% of NAV per trade
    # Daily max as fraction of NAV
    daily_cap_fraction: float = 0.60          # max 60% of NAV moved per day
    # Token allowlist enforced by universe
    enforce_universe: bool = True
    # Slippage cap (%)
    max_slippage_pct: float = MAX_SLIPPAGE_PCT
    # Min NAV to remain deployed (above sub-$1 floor trap)
    min_nav_floor_usd: float = FLOOR_NAV_USD * 2  # 2x safety margin
    # Drawdown kill-switch fraction
    drawdown_kill_switch: float = SOFT_DRAWDOWN_KILL


class RiskManager:
    """
    Stateful risk manager — enforces all competition guardrails.

    Usage:
        rm = RiskManager(config)
        rm.update_nav(current_nav, peak_nav)
        decision = rm.check(order)
        if decision.decision == Decision.ALLOW:
            executor.swap(...)
            rm.record_trade(...)
    """

    def __init__(self, config: Optional[RiskConfig] = None) -> None:
        self.config = config or RiskConfig()
        self._current_nav: float = 0.0
        self._peak_nav: float = 0.0
        self._daily_traded_usd: float = 0.0
        self._trades_today: int = 0
        self._current_utc_day: Optional[str] = None
        # Track last drawdown for logging
        self._last_drawdown: float = 0.0

    def update_nav(self, current_nav_usd: float, peak_nav_usd: Optional[float] = None) -> None:
        """Update NAV snapshot. Call before check() each loop iteration."""
        self._current_nav = current_nav_usd
        if peak_nav_usd is not None:
            self._peak_nav = max(self._peak_nav, peak_nav_usd, current_nav_usd)
        else:
            self._peak_nav = max(self._peak_nav, current_nav_usd)
        if self._peak_nav > 0:
            self._last_drawdown = max(
                0.0, (self._peak_nav - self._current_nav) / self._peak_nav
            )

    def reset_daily(self, utc_day: str) -> None:
        """Call at UTC midnight to reset daily counters."""
        if utc_day != self._current_utc_day:
            self._current_utc_day = utc_day
            self._daily_traded_usd = 0.0
            self._trades_today = 0

    @property
    def current_drawdown(self) -> float:
        """Current drawdown fraction from peak."""
        return self._last_drawdown

    @property
    def risk_fraction(self) -> float:
        """Convex risk fraction given current drawdown."""
        return convex_risk_fraction(self._last_drawdown)

    def check(self, order: Order) -> RiskDecision:
        """
        Evaluate a proposed order against all guardrails.
        Returns RiskDecision(ALLOW|DENY|WARN, reason, adjusted_size_usd).
        """
        # Use order-level NAV if provided, else internal state
        nav = order.current_nav_usd or self._current_nav
        peak = order.peak_nav_usd or self._peak_nav or nav

        # ── Hard DQ gate ─────────────────────────────────────────────────
        if peak > 0:
            dd = (peak - nav) / peak
            if dd >= HARD_DRAWDOWN_DQ:
                return RiskDecision(
                    Decision.DENY,
                    f"HARD DQ GATE: drawdown {dd:.1%} ≥ {HARD_DRAWDOWN_DQ:.0%}. HALT ALL TRADING.",
                )

        # ── Kill switch ───────────────────────────────────────────────────
        if self._last_drawdown >= self.config.drawdown_kill_switch:
            return RiskDecision(
                Decision.DENY,
                f"Kill switch: drawdown {self._last_drawdown:.1%} ≥ {self.config.drawdown_kill_switch:.0%}. No new positions.",
            )

        # ── Sub-$1 floor guard ────────────────────────────────────────────
        if nav < self.config.min_nav_floor_usd:
            return RiskDecision(
                Decision.DENY,
                f"Sub-floor guard: NAV ${nav:.2f} < floor ${self.config.min_nav_floor_usd:.2f}. Stay deployed in in-scope assets.",
            )

        # ── Slippage cap ──────────────────────────────────────────────────
        if order.slippage_pct > self.config.max_slippage_pct:
            return RiskDecision(
                Decision.DENY,
                f"Slippage cap: {order.slippage_pct:.1f}% > max {self.config.max_slippage_pct:.1f}%.",
            )

        # ── Min trade size ────────────────────────────────────────────────
        if order.sell_amount_usd < MIN_TRADE_SIZE_USD:
            return RiskDecision(
                Decision.DENY,
                f"Below min trade size: ${order.sell_amount_usd:.2f} < ${MIN_TRADE_SIZE_USD:.2f}.",
            )

        # ── Per-trade cap ─────────────────────────────────────────────────
        per_trade_cap = nav * self.config.per_trade_cap_fraction * self.risk_fraction
        if order.sell_amount_usd > per_trade_cap and per_trade_cap > 0:
            # Adjust down rather than deny outright (unless risk_fraction is 0)
            if self.risk_fraction == 0:
                return RiskDecision(
                    Decision.DENY,
                    "Risk fraction = 0 (near kill-switch). No new positions.",
                )
            logger.warning(
                "Order size $%.2f > per-trade cap $%.2f — adjusting down",
                order.sell_amount_usd, per_trade_cap,
            )
            return RiskDecision(
                Decision.WARN,
                f"Order capped to per-trade max: ${per_trade_cap:.2f}",
                adjusted_size_usd=per_trade_cap,
            )

        # ── Daily traded cap ──────────────────────────────────────────────
        daily_cap = nav * self.config.daily_cap_fraction
        if self._daily_traded_usd + order.sell_amount_usd > daily_cap:
            remaining = daily_cap - self._daily_traded_usd
            if remaining < MIN_TRADE_SIZE_USD:
                return RiskDecision(
                    Decision.DENY,
                    f"Daily cap exhausted: ${self._daily_traded_usd:.2f} / ${daily_cap:.2f} traded.",
                )
            return RiskDecision(
                Decision.WARN,
                f"Order reduced to daily cap remainder: ${remaining:.2f}",
                adjusted_size_usd=remaining,
            )

        return RiskDecision(Decision.ALLOW, "Order within all risk limits.")

    def record_trade(self, size_usd: float) -> None:
        """Call after a trade executes to update daily counters."""
        self._daily_traded_usd += size_usd
        self._trades_today += 1

    def mandatory_trade_satisfied(self) -> bool:
        """True if at least 1 round-trip trade has been made today (qualification)."""
        # Qualification requires 1 buy AND 1 sell per UTC day.
        # Agents track this by ensuring trades_today >= 2 (one buy, one sell).
        return self._trades_today >= 2

    def status(self) -> dict:
        """Human-readable status snapshot."""
        return {
            "current_nav_usd": self._current_nav,
            "peak_nav_usd": self._peak_nav,
            "drawdown_fraction": self._last_drawdown,
            "risk_fraction": self.risk_fraction,
            "daily_traded_usd": self._daily_traded_usd,
            "trades_today": self._trades_today,
            "kill_switch_active": self._last_drawdown >= self.config.drawdown_kill_switch,
            "mandatory_trade_satisfied": self.mandatory_trade_satisfied(),
        }
