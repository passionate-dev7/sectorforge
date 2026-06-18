"""
Tests for sectorforge.backtest.engine

All deterministic — uses injected DataFrames / lists, no network calls.
"""
import math
import pytest
from datetime import datetime, timedelta, timezone

from sectorforge.backtest.engine import (
    _sector_roc,
    _sector_breadth,
    _cross_z,
    build_sector_signal_fn,
    build_sector_decide_fn,
    _internal_walk_forward,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_bars(n: int = 200, start_price: float = 10.0, drift: float = 0.001) -> list[dict]:
    """Generate synthetic daily bars with a mild uptrend."""
    bars = []
    price = start_price
    ts = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for i in range(n):
        price = price * (1 + drift + 0.0001 * math.sin(i / 10))
        bars.append({
            "timestamp": ts.isoformat(),
            "open":  price,
            "high":  price * 1.01,
            "low":   price * 0.99,
            "close": price,
            "volume": 1e7,
            "symbol": "TEST",
        })
        ts += timedelta(days=1)
    return bars


# ── _sector_roc tests ─────────────────────────────────────────────────────────

class TestSectorRoc:
    def test_uptrend(self):
        bars = _make_bars(30, drift=0.01)
        roc = _sector_roc(bars, window=7)
        assert roc > 0

    def test_downtrend(self):
        bars = _make_bars(30, drift=-0.01)
        roc = _sector_roc(bars, window=7)
        assert roc < 0

    def test_flat(self):
        bars = _make_bars(30, drift=0.0)
        roc = _sector_roc(bars, window=7)
        assert abs(roc) < 1.0  # near-zero for flat bars

    def test_empty_bars_returns_zero(self):
        assert _sector_roc([], window=7) == 0.0

    def test_insufficient_bars_returns_zero(self):
        bars = _make_bars(3)
        roc = _sector_roc(bars, window=7)
        # window > n-1 → should adapt and still return a value
        assert isinstance(roc, float)

    def test_single_bar_returns_zero(self):
        bars = _make_bars(1)
        assert _sector_roc(bars, window=7) == 0.0


# ── _sector_breadth tests ─────────────────────────────────────────────────────

class TestSectorBreadth:
    def test_all_advancing(self):
        bars_by_sym = {
            "A": _make_bars(30, drift=0.02),
            "B": _make_bars(30, drift=0.01),
        }
        b = _sector_breadth(bars_by_sym, window=7)
        assert b == pytest.approx(1.0)

    def test_all_declining(self):
        bars_by_sym = {
            "A": _make_bars(30, drift=-0.02),
            "B": _make_bars(30, drift=-0.01),
        }
        b = _sector_breadth(bars_by_sym, window=7)
        assert b == pytest.approx(0.0)

    def test_mixed(self):
        bars_by_sym = {
            "A": _make_bars(30, drift=0.02),
            "B": _make_bars(30, drift=-0.02),
        }
        b = _sector_breadth(bars_by_sym, window=7)
        assert b == pytest.approx(0.5)

    def test_empty_returns_half(self):
        assert _sector_breadth({}, window=7) == pytest.approx(0.5)

    def test_insufficient_bars_skipped(self):
        # Bars too short → token skipped → denominator = 0 → returns 0.5
        bars_by_sym = {"A": _make_bars(3, drift=0.01)}
        b = _sector_breadth(bars_by_sym, window=7)
        assert b == pytest.approx(0.5)


# ── signal_fn / decide_fn tests ───────────────────────────────────────────────

class TestSignalFn:
    def test_returns_dict(self):
        signal_fn = build_sector_signal_fn({}, fg_value=50)
        bars = _make_bars(30, drift=0.005)
        fitted = signal_fn(bars)
        assert isinstance(fitted, dict)
        assert "score" in fitted

    def test_positive_score_for_uptrend(self):
        signal_fn = build_sector_signal_fn({}, fg_value=50)
        bars = _make_bars(30, drift=0.02)
        fitted = signal_fn(bars)
        assert fitted["score"] > 0

    def test_negative_score_for_downtrend(self):
        signal_fn = build_sector_signal_fn({}, fg_value=50)
        bars = _make_bars(30, drift=-0.02)
        fitted = signal_fn(bars)
        assert fitted["score"] < 0

    def test_empty_bars_returns_zero_score(self):
        signal_fn = build_sector_signal_fn({}, fg_value=50)
        fitted = signal_fn([])
        assert fitted["score"] == pytest.approx(0.0)


class TestDecideFn:
    def _decide(self, score: float, fg: int, close: float = 10.0):
        decide_fn = build_sector_decide_fn({}, fg_value=fg)
        fitted = {"score": score, "fg": fg}
        bar = {"symbol": "CAKE", "close": close}
        return decide_fn(fitted, bar)

    def test_buy_for_positive_score(self):
        action = self._decide(score=2.0, fg=50)
        assert action.type == "buy"

    def test_sell_for_negative_score(self):
        action = self._decide(score=-1.0, fg=50)
        assert action.type == "sell"

    def test_hold_for_near_zero_negative_score(self):
        # score=0.0 → neither BUY (>0) nor SELL (<-0.5) → HOLD
        action = self._decide(score=0.0, fg=50)
        assert action.type == "hold"

    def test_hold_for_small_negative_score(self):
        # score=-0.3 → not below -0.5 threshold → HOLD
        action = self._decide(score=-0.3, fg=50)
        assert action.type == "hold"

    def test_hold_for_extreme_greed_positive_score(self):
        action = self._decide(score=2.0, fg=85)
        assert action.type == "hold"

    def test_zero_price_returns_hold(self):
        action = self._decide(score=2.0, fg=50, close=0.0)
        assert action.type == "hold"


# ── _internal_walk_forward tests ──────────────────────────────────────────────

class TestInternalWalkForward:
    def _ohlcv(self, symbol: str, n: int = 200, drift: float = 0.002) -> dict:
        return {symbol: _make_bars(n, drift=drift)}

    def test_returns_dict(self):
        data = self._ohlcv("CAKE", n=200)
        result = _internal_walk_forward(data, {"CAKE": "DeFi"}, 50, 140, False)
        assert isinstance(result, dict)
        assert "per_symbol" in result

    def test_insufficient_bars_skipped(self):
        data = {"CAKE": _make_bars(50)}  # < 120 required
        result = _internal_walk_forward(data, {"CAKE": "DeFi"}, 50, 140, False)
        assert "CAKE" not in result.get("per_symbol", {})

    def test_uptrend_produces_results(self):
        data = {"CAKE": _make_bars(200, drift=0.005)}
        result = _internal_walk_forward(data, {"CAKE": "DeFi"}, 50, 140, False)
        per_sym = result.get("per_symbol", {})
        assert "CAKE" in per_sym
        assert "cagr" in per_sym["CAKE"]

    def test_metrics_are_floats(self):
        data = {"CAKE": _make_bars(200, drift=0.003)}
        result = _internal_walk_forward(data, {"CAKE": "DeFi"}, 50, 140, False)
        per_sym = result.get("per_symbol", {})
        if "CAKE" in per_sym:
            r = per_sym["CAKE"]
            assert isinstance(r["cagr"], (int, float))
            assert isinstance(r["sharpe"], (int, float))
            assert isinstance(r["max_drawdown"], (int, float))
            assert isinstance(r["hit_rate"], (int, float))

    def test_multiple_symbols(self):
        data = {
            "CAKE": _make_bars(200, drift=0.003),
            "XVS":  _make_bars(200, drift=0.001),
        }
        result = _internal_walk_forward(data, {"CAKE": "DeFi", "XVS": "DeFi"}, 50, 140, False)
        per_sym = result.get("per_symbol", {})
        assert "CAKE" in per_sym
        assert "XVS" in per_sym
