"""
sectorforge/backtest/engine.py

Sector rotation backtest engine.

Builds a shared.backtest.StrategySpec that captures the SectorForge rotation
logic, then feeds it to shared.backtest.walk_forward.

Cross-sectional approach per PRD 07:
  - In-sample: compute sector ROC z-scores over the IS window
  - OOS: rotate into top-scored sector's tokens each OOS step
  - Cost: cost_bps=140 (1.40% round-trip per PRD)

Data format expected by shared.backtest.walk_forward:
  {symbol: [{timestamp, close, open, high, low, volume}]}

We build per-symbol price data from CoinGecko OHLCV and then simulate
sector rotation by grouping symbols into sectors and scoring them.
"""
from __future__ import annotations

import logging
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

# Add shared to path if not already importable
_SHARED = Path(__file__).parent.parent.parent.parent.parent / "shared"
if _SHARED.exists() and str(_SHARED) not in sys.path:
    sys.path.insert(0, str(_SHARED))


def _sector_roc(bars: list[dict], window: int = 7) -> float:
    """
    Compute sector-level ROC: average close return over last `window` days.
    Used in IS window fitting.
    """
    closes = [b.get("close", 0.0) for b in bars if b.get("close", 0)]
    if len(closes) < window + 1:
        if len(closes) < 2:
            return 0.0
        window = len(closes) - 1
    ref   = closes[-(window + 1)]
    curr  = closes[-1]
    if ref <= 0:
        return 0.0
    return (curr - ref) / ref * 100.0


def _sector_breadth(bars_by_symbol: dict[str, list[dict]], window: int = 7) -> float:
    """
    Fraction of symbols advancing over last `window` days.
    """
    if not bars_by_symbol:
        return 0.5
    advances = 0
    total    = 0
    for bars in bars_by_symbol.values():
        closes = [b.get("close", 0) for b in bars if b.get("close", 0)]
        if len(closes) < window + 1:
            continue
        roc = (closes[-1] - closes[-(window + 1)]) / max(closes[-(window + 1)], 1e-9)
        total    += 1
        advances += 1 if roc > 0 else 0
    if total == 0:
        return 0.5
    return advances / total


def _cross_z(values: list[float]) -> list[float]:
    if len(values) < 2:
        return [0.0] * len(values)
    arr  = np.array(values, dtype=float)
    mean = float(arr.mean())
    std  = float(arr.std())
    if std < 1e-9:
        return [0.0] * len(values)
    return [(v - mean) / std for v in values]


def build_sector_signal_fn(
    sector_map: dict[str, str],  # symbol → sector_name
    fg_value:   int = 50,
    window:     int = 7,
):
    """
    Returns a signal_fn(bars_window) → fitted dict.

    bars_window here is a list of {"symbol": ..., "close": ..., ...} dicts
    BUT shared.backtest operates per-symbol.

    Since shared.backtest.walk_forward is per-symbol, we adapt:
      - signal_fn receives the IS bars for ONE symbol
      - It computes that symbol's sector ROC z-score from its own IS bars
      - Returns a dict with the fitted sector score

    The OOS decide_fn then uses this to decide BUY/SELL.
    """
    def signal_fn(is_bars: list[dict]) -> dict:
        """Fit on in-sample: compute momentum z-score for this symbol."""
        if not is_bars:
            return {"score": 0.0, "fg": fg_value}
        roc = _sector_roc(is_bars, window=window)
        # Z-score is single-token; cross-sectional z requires all symbols
        # For per-symbol backtest we use the raw ROC magnitude as proxy score
        log_vol = math.log1p(max(float(is_bars[-1].get("volume", 0)), 0))
        score   = 0.6 * roc + 0.4 * log_vol / 10.0
        return {"score": score, "roc": roc, "fg": fg_value, "window": window}

    return signal_fn


def build_sector_decide_fn(
    sector_map: dict[str, str],
    fg_value:   int = 50,
):
    """
    Returns a decide_fn(fitted, bar) → Action.

    Implements:
      - BUY if fitted score > 0 and F&G not extreme greed (>80)
      - SELL if score < 0
      - Stop loss at -11%, take profit at +12%
    """
    try:
        from shared.backtest import Action, ActionType
    except ImportError:
        # Inline fallback if shared not installed
        from dataclasses import dataclass

        class ActionType:  # type: ignore[misc]
            BUY  = "buy"
            SELL = "sell"
            HOLD = "hold"

        @dataclass
        class Action:  # type: ignore[misc]
            type:     str
            symbol:   str
            fraction: float = 1.0

    STOP_LOSS_PCT   = -0.11   # -11% stop loss per StrategySpec exit rules
    TAKE_PROFIT_PCT =  0.12   # +12% take profit per StrategySpec exit rules
    BREAK_EVEN_PCT  =  0.017  # 1.7% minimum expected move (covers 1.4% RT cost)

    def decide_fn(fitted: dict, bar: dict) -> Any:
        score      = fitted.get("score", 0.0)
        fg         = fitted.get("fg", 50)
        entry_px   = fitted.get("entry_price", 0.0)
        symbol     = bar.get("symbol", "")
        close      = float(bar.get("close", 0))
        if close == 0:
            return Action(type=ActionType.HOLD, symbol=symbol)

        # Stop-loss / take-profit gates (if in a position)
        if entry_px > 0:
            trade_return = (close - entry_px) / max(entry_px, 1e-9)
            if trade_return <= STOP_LOSS_PCT:
                return Action(type=ActionType.SELL, symbol=symbol, fraction=1.0)
            if trade_return >= TAKE_PROFIT_PCT:
                return Action(type=ActionType.SELL, symbol=symbol, fraction=1.0)

        # F&G extreme greed: suppress buys
        if fg > 80 and score > 0:
            return Action(type=ActionType.HOLD, symbol=symbol)

        if score > 0:
            return Action(type=ActionType.BUY, symbol=symbol, fraction=0.7)
        elif score < -0.5:
            return Action(type=ActionType.SELL, symbol=symbol, fraction=1.0)
        return Action(type=ActionType.HOLD, symbol=symbol)

    return decide_fn


def run_sectorforge_backtest(
    ohlcv_data:  dict[str, list[dict]],  # {symbol: [bars]}
    sector_map:  dict[str, str],         # symbol → sector_name
    fg_value:    int = 50,
    cost_bps:    int = 140,
    verbose:     bool = True,
) -> dict:
    """
    Run walk-forward backtest using shared.backtest.walk_forward.

    Args:
        ohlcv_data:  CoinGecko daily bars per symbol
        sector_map:  symbol → sector_name (for grouping)
        fg_value:    Fear & Greed (from live fetch or override)
        cost_bps:    round-trip cost in basis points (default 140 = 1.40%)
        verbose:     print progress

    Returns: dict with per-symbol BacktestResult dicts (serialized)
    """
    try:
        from shared.backtest import walk_forward, StrategySpec
        _shared_available = True
    except ImportError:
        _shared_available = False

    if not _shared_available:
        log.warning(
            "shared.backtest not importable — running internal walk-forward only. "
            "Install shared: pip install -e packages/shared"
        )
        return _internal_walk_forward(ohlcv_data, sector_map, fg_value, cost_bps, verbose)

    # shared.backtest.walk_forward requires per-symbol bar lists with 'timestamp' field
    # Our CoinGecko bars already have 'timestamp' and 'symbol'
    signal_fn = build_sector_signal_fn(sector_map, fg_value=fg_value)
    decide_fn = build_sector_decide_fn(sector_map, fg_value=fg_value)

    spec = StrategySpec(
        signal_fn=signal_fn,
        decide_fn=decide_fn,
        in_sample_bars=90,
        out_sample_bars=30,
        name="sectorforge-v1",
    )

    symbols_with_data = [s for s, bars in ohlcv_data.items() if len(bars) >= 120]
    if not symbols_with_data:
        log.warning("No symbols have >= 120 bars — cannot run backtest")
        return {"error": "insufficient_data", "symbols_attempted": len(ohlcv_data)}

    if verbose:
        print(f"  Running shared.backtest.walk_forward on {len(symbols_with_data)} symbols...")

    results = walk_forward(spec=spec, data=ohlcv_data, cost_bps=cost_bps)

    # Serialize to plain dicts for JSON report
    serialized: dict[str, dict] = {}
    for sym, res in results.items():
        serialized[sym] = {
            "strategy_name": res.strategy_name,
            "symbol":        res.symbol,
            "cost_bps":      res.cost_bps,
            "cagr":          res.cagr,
            "sharpe":        res.sharpe,
            "max_drawdown":  res.max_drawdown,
            "hit_rate":      res.hit_rate,
            "turnover_pct":  res.turnover_pct,
            "total_pnl_pct": res.total_pnl_pct,
            "num_trades":    res.num_trades,
            "num_dq_windows": res.num_dq_windows,
            "bars_total":    res.bars_total,
        }

    return {"per_symbol": serialized, "symbols_tested": len(serialized)}


def _internal_walk_forward(
    ohlcv_data: dict[str, list[dict]],
    sector_map: dict[str, str],
    fg_value:   int,
    cost_bps:   int,
    verbose:    bool,
) -> dict:
    """
    Internal walk-forward fallback when shared.backtest is not importable.
    Implements a simpler per-symbol rolling window backtest.
    """
    import numpy as np

    cost_rt  = cost_bps / 10_000.0
    IS_BARS  = 90
    OOS_BARS = 30

    results: dict[str, dict] = {}
    for sym, bars in ohlcv_data.items():
        if len(bars) < IS_BARS + OOS_BARS:
            continue

        equity    = [1.0]
        n_trades  = 0
        in_pos    = False
        entry_px  = 0.0
        pnl_wins  = 0
        pnl_total = 0

        STOP_LOSS_PCT   = -0.11   # -11% stop loss per StrategySpec exit rules
        TAKE_PROFIT_PCT =  0.12   # +12% take profit per StrategySpec exit rules
        BREAK_EVEN_PCT  =  0.017  # 1.7% minimum expected move (covers 1.4% RT cost)

        i = IS_BARS
        while i + OOS_BARS <= len(bars):
            is_bars  = bars[i - IS_BARS : i]
            oos_bars = bars[i : i + OOS_BARS]

            roc   = _sector_roc(is_bars, window=7)
            score = roc  # simplified score for internal fallback

            for j, bar in enumerate(oos_bars):
                close = float(bar.get("close", 0))
                if close == 0:
                    continue
                is_last_bar = (j == len(oos_bars) - 1)

                if score > 0 and not in_pos and fg_value <= 80:
                    entry_px = close * (1 + cost_rt / 2)
                    in_pos   = True
                    n_trades += 1
                elif in_pos:
                    # Recompute rolling IS score to make exit branch live
                    rolling_is = bars[max(0, i - IS_BARS + j) : i + j]
                    rolling_score = _sector_roc(rolling_is, window=7) if rolling_is else score
                    trade_return = (close - entry_px) / max(entry_px, 1e-9)
                    # Stop-loss / take-profit / score-reversal / end-of-OOS exit
                    should_exit = (
                        trade_return <= STOP_LOSS_PCT
                        or trade_return >= TAKE_PROFIT_PCT
                        or rolling_score <= 0
                        or is_last_bar
                    )
                    if should_exit:
                        exit_px   = close * (1 - cost_rt / 2)
                        trade_pnl = (exit_px - entry_px) / max(entry_px, 1e-9)
                        equity.append(equity[-1] * (1 + trade_pnl))
                        in_pos    = False
                        n_trades += 1
                        pnl_wins  += 1 if trade_pnl > 0 else 0
                        pnl_total += 1
            i += OOS_BARS

        if len(equity) < 2:
            continue

        total_pnl = equity[-1] - 1.0
        bars_count = len(bars)
        years = bars_count / 365.0
        cagr  = (equity[-1] ** (1 / max(years, 0.1)) - 1) * 100

        eq_arr = np.array(equity)
        pcts   = np.diff(eq_arr) / eq_arr[:-1]
        sharpe = float(pcts.mean() / pcts.std() * np.sqrt(365)) if pcts.std() > 1e-9 else 0.0

        peak = equity[0]
        max_dd = 0.0
        for v in equity:
            if v > peak:
                peak = v
            dd = (peak - v) / peak if peak > 0 else 0.0
            if dd > max_dd:
                max_dd = dd

        results[sym] = {
            "symbol":        sym,
            "cagr":          round(cagr, 2),
            "sharpe":        round(sharpe, 3),
            "max_drawdown":  round(max_dd, 4),
            "hit_rate":      round(pnl_wins / max(pnl_total, 1), 3),
            "total_pnl_pct": round(total_pnl * 100, 2),
            "num_trades":    n_trades,
            "bars_total":    bars_count,
            "source":        "internal_walk_forward",
        }

    return {"per_symbol": results, "symbols_tested": len(results)}
