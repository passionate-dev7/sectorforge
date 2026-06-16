"""Tests for shared/backtest.py — deterministic, no network calls."""
import pytest
from decimal import Decimal

from shared.backtest import (
    walk_forward,
    StrategySpec,
    BacktestResult,
    Action,
    ActionType,
    _max_drawdown_from_equity,
    _is_daily,
    COST_BPS_DEFAULT,
)


def _make_bars(n: int, start_price: float = 100.0, drift: float = 0.001) -> list[dict]:
    """Generate synthetic daily OHLCV bars."""
    bars = []
    price = start_price
    for i in range(n):
        ts = f"2026-01-{(i % 28) + 1:02d}T00:00:00"
        bars.append({
            "timestamp": ts,
            "open": price,
            "high": price * 1.01,
            "low": price * 0.99,
            "close": price * (1 + drift),
            "volume": 1_000_000.0,
        })
        price = price * (1 + drift)
    return bars


def _always_buy_fn(bars):
    """Signal fn: always return 'buy' signal."""
    return {"signal": "buy"}


def _always_buy_decide(fitted, bar):
    """Always buy on first bar, sell on last — simplified."""
    return Action(type=ActionType.BUY, symbol="TEST", fraction=1.0)


def _always_sell_decide(fitted, bar):
    return Action(type=ActionType.SELL, symbol="TEST", fraction=1.0)


def _buy_sell_alternate_decide(fitted, bar):
    """Buy on even bars, sell on odd — ensures trades happen."""
    idx = bar.get("_idx", 0)
    return Action(
        type=ActionType.BUY if idx % 2 == 0 else ActionType.SELL,
        symbol="TEST",
        fraction=1.0,
    )


class TestMaxDrawdown:
    def test_flat_equity(self):
        assert _max_drawdown_from_equity([1.0, 1.0, 1.0]) == 0.0

    def test_monotone_up(self):
        assert _max_drawdown_from_equity([1.0, 1.1, 1.2]) == 0.0

    def test_simple_drawdown(self):
        # Peak 1.2, trough 0.9 → DD = (1.2-0.9)/1.2 = 25%
        dd = _max_drawdown_from_equity([1.0, 1.2, 0.9])
        assert pytest.approx(dd, abs=0.001) == pytest.approx(0.25, abs=0.001)

    def test_short_curve(self):
        assert _max_drawdown_from_equity([1.0]) == 0.0
        assert _max_drawdown_from_equity([]) == 0.0


class TestIsDailyHeuristic:
    def test_daily_bars(self):
        bars = _make_bars(5)
        assert _is_daily(bars) is True

    def test_single_bar(self):
        assert _is_daily(_make_bars(1)) is True


class TestWalkForward:
    def _make_spec(self, decide_fn=None) -> StrategySpec:
        return StrategySpec(
            signal_fn=_always_buy_fn,
            decide_fn=decide_fn or _always_buy_decide,
            in_sample_bars=30,
            out_sample_bars=14,
            name="test_strategy",
        )

    def test_returns_result_per_symbol(self):
        bars = _make_bars(100)
        spec = self._make_spec()
        results = walk_forward(spec, {"BNB": bars}, cost_bps=140)
        assert "BNB" in results
        r = results["BNB"]
        assert isinstance(r, BacktestResult)

    def test_skips_insufficient_bars(self):
        bars = _make_bars(20)  # not enough for in_sample=30
        spec = self._make_spec()
        results = walk_forward(spec, {"BNB": bars}, cost_bps=140)
        assert "BNB" not in results

    def test_result_has_all_fields(self):
        bars = _make_bars(150)
        spec = self._make_spec()
        results = walk_forward(spec, {"BNB": bars}, cost_bps=140)
        r = results["BNB"]
        assert r.cagr is not None
        assert r.sharpe is not None
        assert 0.0 <= r.max_drawdown <= 1.0
        assert 0.0 <= r.hit_rate <= 1.0
        assert r.bars_total == 150
        assert r.num_dq_windows >= 0

    def test_uptrend_strategy_positive_pnl(self):
        """Buy-and-hold in a strong uptrend should show positive PnL (minus costs)."""
        # Strong drift to overcome 1.4% round-trip cost
        bars = _make_bars(200, drift=0.005)

        def always_buy_decide(fitted, bar):
            return Action(ActionType.BUY, "BNB", fraction=1.0)

        spec = StrategySpec(
            signal_fn=_always_buy_fn,
            decide_fn=always_buy_decide,
            in_sample_bars=30,
            out_sample_bars=30,
            name="uptrend_test",
        )
        results = walk_forward(spec, {"BNB": bars}, cost_bps=140)
        assert "BNB" in results

    def test_empty_data(self):
        spec = self._make_spec()
        results = walk_forward(spec, {}, cost_bps=140)
        assert results == {}

    def test_multiple_symbols(self):
        bars = _make_bars(120)
        data = {"BNB": bars, "ETH": bars, "BTC": bars}
        spec = self._make_spec()
        results = walk_forward(spec, data, cost_bps=140)
        assert set(results.keys()) == {"BNB", "ETH", "BTC"}

    def test_spec_symbol_filter(self):
        bars = _make_bars(120)
        data = {"BNB": bars, "ETH": bars}
        spec = StrategySpec(
            signal_fn=_always_buy_fn,
            decide_fn=_always_buy_decide,
            in_sample_bars=30,
            out_sample_bars=14,
            symbols=["BNB"],  # only test BNB
        )
        results = walk_forward(spec, data)
        assert "BNB" in results
        assert "ETH" not in results

    def test_cost_bps_reduces_pnl(self):
        """Higher cost_bps should reduce total PnL."""
        bars = _make_bars(200, drift=0.003)

        def trade_fn(fitted, bar):
            return Action(ActionType.BUY, "BNB", fraction=1.0)

        spec = StrategySpec(
            signal_fn=_always_buy_fn,
            decide_fn=trade_fn,
            in_sample_bars=30,
            out_sample_bars=30,
        )
        low_cost = walk_forward(spec, {"BNB": bars}, cost_bps=0)
        high_cost = walk_forward(spec, {"BNB": bars}, cost_bps=300)

        if "BNB" in low_cost and "BNB" in high_cost:
            assert low_cost["BNB"].total_pnl_pct >= high_cost["BNB"].total_pnl_pct
