"""
shared/portfolio.py — portfolio state tracking.

Tracks positions, NAV (net asset value in USD), equity curve for drawdown
calculation, and PnL.

Competition scoring context:
  - NAV must stay above $1 every hour (sub-$1 floor = 0% for that hour).
  - Drawdown measured peak-to-trough on hourly USD equity.
  - Only in-scope BEP-20 assets count toward NAV.
  - WBNB is route-hop only; native BNB is gas only — neither is scored.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

logger = logging.getLogger(__name__)

# Symbols that are NOT counted toward scored NAV
_UNSCORED_SYMBOLS = {"WBNB", "BNB"}


@dataclass
class Position:
    """A single token holding."""
    symbol: str
    amount: Decimal        # token units
    avg_cost_usd: Decimal  # USD per token at time of purchase
    current_price_usd: Decimal = Decimal("0")

    @property
    def cost_basis_usd(self) -> Decimal:
        return self.amount * self.avg_cost_usd

    @property
    def market_value_usd(self) -> Decimal:
        return self.amount * self.current_price_usd

    @property
    def unrealized_pnl_usd(self) -> Decimal:
        return self.market_value_usd - self.cost_basis_usd

    @property
    def unrealized_pnl_pct(self) -> float:
        if self.cost_basis_usd == 0:
            return 0.0
        return float((self.unrealized_pnl_usd / self.cost_basis_usd) * 100)


class Portfolio:
    """
    Tracks all positions and equity history for the competition window.

    Usage:
        p = Portfolio(initial_nav_usd=100.0)
        p.update_price("BNB", Decimal("620.0"))
        p.record_trade(sell_sym="USDT", buy_sym="BNB",
                       sell_amount=Decimal("50"), buy_amount=Decimal("0.08"),
                       price_usd=Decimal("625.0"))
        p.snapshot_hourly()   # call once per hour
        print(p.nav_usd, p.max_drawdown(), p.pnl_pct())
    """

    def __init__(self, initial_nav_usd: float = 0.0) -> None:
        self._positions: dict[str, Position] = {}
        self._initial_nav_usd: Decimal = Decimal(str(initial_nav_usd))
        self._realized_pnl_usd: Decimal = Decimal("0")
        # Hourly equity snapshots for drawdown
        self._equity_history: list[Decimal] = []
        self._peak_nav: Decimal = self._initial_nav_usd
        self._start_nav: Decimal = self._initial_nav_usd

    # ── Position management ──────────────────────────────────────────────

    def add_position(
        self,
        symbol: str,
        amount: Decimal,
        cost_usd_per_token: Decimal,
    ) -> None:
        """Add or update a position (e.g. after a buy swap)."""
        sym = symbol.upper()
        if sym in self._positions:
            pos = self._positions[sym]
            # VWAP average cost
            total_cost = pos.cost_basis_usd + (amount * cost_usd_per_token)
            total_amount = pos.amount + amount
            if total_amount > 0:
                pos.avg_cost_usd = total_cost / total_amount
            pos.amount = total_amount
        else:
            self._positions[sym] = Position(
                symbol=sym,
                amount=amount,
                avg_cost_usd=cost_usd_per_token,
                current_price_usd=cost_usd_per_token,
            )

    def reduce_position(
        self,
        symbol: str,
        amount: Decimal,
        sale_price_usd: Decimal,
    ) -> Decimal:
        """
        Reduce a position after a sell swap. Returns realized PnL in USD.
        """
        sym = symbol.upper()
        if sym not in self._positions:
            logger.warning("reduce_position: no position in %s", sym)
            return Decimal("0")
        pos = self._positions[sym]
        sold = min(amount, pos.amount)
        realized = (sale_price_usd - pos.avg_cost_usd) * sold
        self._realized_pnl_usd += realized
        pos.amount -= sold
        if pos.amount <= 0:
            del self._positions[sym]
        return realized

    def record_trade(
        self,
        sell_sym: str,
        buy_sym: str,
        sell_amount: Decimal,
        buy_amount: Decimal,
        price_usd: Decimal,  # USD price of buy_sym at execution
    ) -> None:
        """
        Record a completed TWAK swap.
        sell_sym → buy_sym means we sold sell_amount of sell_sym and received
        buy_amount of buy_sym at price_usd per buy_sym.
        """
        sell_sym = sell_sym.upper()
        buy_sym = buy_sym.upper()

        # Get cost-basis of what we sold
        sold_pos = self._positions.get(sell_sym)
        sell_price = sold_pos.current_price_usd if sold_pos else Decimal("0")

        # Record sell
        self.reduce_position(sell_sym, sell_amount, sell_price)

        # Record buy
        self.add_position(buy_sym, buy_amount, price_usd)

    def update_price(self, symbol: str, price_usd: Decimal) -> None:
        """Update current market price for a held token."""
        sym = symbol.upper()
        if sym in self._positions:
            self._positions[sym].current_price_usd = price_usd

    def update_prices(self, prices: dict[str, float]) -> None:
        """Bulk update prices. prices = {symbol: usd_price}."""
        for sym, price in prices.items():
            self.update_price(sym, Decimal(str(price)))

    # ── NAV and metrics ──────────────────────────────────────────────────

    @property
    def nav_usd(self) -> Decimal:
        """Total NAV of in-scope positions in USD."""
        total = Decimal("0")
        for sym, pos in self._positions.items():
            if sym not in _UNSCORED_SYMBOLS:
                total += pos.market_value_usd
        return total

    @property
    def positions(self) -> dict[str, Position]:
        return dict(self._positions)

    def deployed_fraction(self) -> float:
        """Fraction of NAV in non-stablecoin positions."""
        from .universe import _QUOTE_SYMBOLS
        stables = _QUOTE_SYMBOLS
        total = self.nav_usd
        if total == 0:
            return 0.0
        deployed = sum(
            pos.market_value_usd
            for sym, pos in self._positions.items()
            if sym not in stables and sym not in _UNSCORED_SYMBOLS
        )
        return float(deployed / total)

    def snapshot_hourly(self) -> None:
        """
        Record current NAV in equity history (call once per hour).
        Updates peak NAV tracker.
        """
        nav = self.nav_usd
        self._equity_history.append(nav)
        if nav > self._peak_nav:
            self._peak_nav = nav
        logger.debug("Hourly snapshot: NAV=$%.2f peak=$%.2f", float(nav), float(self._peak_nav))

    def max_drawdown(self) -> float:
        """
        Peak-to-trough drawdown fraction over all hourly snapshots.
        Returns 0.0 if fewer than 2 snapshots.
        """
        if len(self._equity_history) < 2:
            return 0.0
        peak = self._equity_history[0]
        max_dd = 0.0
        for val in self._equity_history:
            if val > peak:
                peak = val
            if peak > 0:
                dd = float((peak - val) / peak)
                if dd > max_dd:
                    max_dd = dd
        return max_dd

    def current_drawdown(self) -> float:
        """Drawdown from peak to current NAV."""
        nav = self.nav_usd
        if self._peak_nav == 0:
            return 0.0
        return max(0.0, float((self._peak_nav - nav) / self._peak_nav))

    def pnl_usd(self) -> Decimal:
        """Total PnL (realized + unrealized) vs start NAV."""
        unrealized = sum(
            pos.unrealized_pnl_usd
            for sym, pos in self._positions.items()
            if sym not in _UNSCORED_SYMBOLS
        )
        return self._realized_pnl_usd + unrealized

    def pnl_pct(self) -> float:
        """PnL as percentage of starting NAV."""
        if self._start_nav == 0:
            return 0.0
        return float((self.pnl_usd() / self._start_nav) * 100)

    def to_dict(self) -> dict:
        """Serialisable snapshot for logbook."""
        return {
            "nav_usd": float(self.nav_usd),
            "peak_nav_usd": float(self._peak_nav),
            "start_nav_usd": float(self._start_nav),
            "pnl_usd": float(self.pnl_usd()),
            "pnl_pct": self.pnl_pct(),
            "max_drawdown": self.max_drawdown(),
            "current_drawdown": self.current_drawdown(),
            "deployed_fraction": self.deployed_fraction(),
            "realized_pnl_usd": float(self._realized_pnl_usd),
            "positions": {
                sym: {
                    "amount": float(pos.amount),
                    "avg_cost_usd": float(pos.avg_cost_usd),
                    "current_price_usd": float(pos.current_price_usd),
                    "market_value_usd": float(pos.market_value_usd),
                    "unrealized_pnl_usd": float(pos.unrealized_pnl_usd),
                }
                for sym, pos in self._positions.items()
            },
            "equity_history_count": len(self._equity_history),
        }
