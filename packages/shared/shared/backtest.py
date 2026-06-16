"""
shared/backtest.py — walk-forward backtester for Track-2 strategy validation.

Used by:
  - packages/pulselead  (KOL→social→price lead-lag skill)
  - packages/crossflow  (exchange-flow vs price divergence skill)
  - Agent validation across all 3 Track-1 agents

Competition context (from HACKATHON-CONSTRAINTS.md):
  - Simulated cost: ~1.4% round-trip (cost_bps=140 default).
  - Universe: 149 BEP-20 tokens.
  - Scoring: % return start→end; min 1 trade/UTC day; 30% DD = DQ.
  - Hunt 3–5% moves; low turnover wins on cost basis.

walk_forward(spec, data, cost_bps=140) → BacktestResult

spec: StrategySpec defining signal generation and execution logic.
data: dict[symbol] → list of OHLCV-like dicts with {"timestamp", "open",
      "high", "low", "close", "volume", "signal"} — signal is optional and
      injected by the strategy spec's signal_fn.

The backtester:
  1. Splits data into rolling in-sample / out-of-sample windows.
  2. Calls spec.signal_fn(in_sample_window) → fitted model/params.
  3. Calls spec.decide_fn(fitted, out_sample_bar) → Action.
  4. Simulates execution with slippage + cost.
  5. Returns aggregate metrics.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable, Optional

import numpy as np

logger = logging.getLogger(__name__)

COST_BPS_DEFAULT = 140  # 1.40% round-trip simulated cost
HARD_DD_LIMIT = 0.30    # disqualification threshold


# ── Action types ─────────────────────────────────────────────────────────

class ActionType:
    BUY = "buy"
    SELL = "sell"
    HOLD = "hold"


@dataclass
class Action:
    type: str                   # ActionType.BUY / SELL / HOLD
    symbol: str
    fraction: float = 1.0      # fraction of portfolio to trade (0–1)


# ── Strategy spec interface ───────────────────────────────────────────────

@dataclass
class StrategySpec:
    """
    Define a strategy for walk_forward.

    signal_fn(bars: list[dict]) → Any
        Fit/train on the in-sample window. Return whatever params the
        decide_fn needs (e.g. a fitted model, mean/std scalers, etc.).

    decide_fn(fitted: Any, bar: dict) → Action
        Given the fitted params and the latest out-of-sample bar,
        return an Action.

    in_sample_bars: number of bars for the training window.
    out_sample_bars: number of bars for each test window (step size).
    symbols: list of symbols to test (default: all in universe).
    """
    signal_fn: Callable[[list[dict]], Any]
    decide_fn: Callable[[Any, dict], Action]
    in_sample_bars: int = 60
    out_sample_bars: int = 14
    symbols: list[str] = field(default_factory=list)
    name: str = "strategy"


# ── Result types ─────────────────────────────────────────────────────────

@dataclass
class WindowResult:
    """Metrics for a single out-of-sample window."""
    start_ts: str
    end_ts: str
    pnl_pct: float
    num_trades: int
    max_drawdown: float
    disqualified: bool  # True if DD hit 30%


@dataclass
class BacktestResult:
    """Aggregate metrics across all walk-forward windows."""
    strategy_name: str
    symbol: str
    cost_bps: int
    windows: list[WindowResult]
    # Aggregate metrics
    cagr: float              # compound annual growth rate (%)
    sharpe: float            # annualised Sharpe (risk-free = 0)
    max_drawdown: float      # worst DD across all windows
    hit_rate: float          # fraction of windows with positive PnL
    turnover_pct: float      # average % of portfolio traded per bar
    total_pnl_pct: float     # end-to-end return across all windows
    num_trades: int
    num_dq_windows: int      # windows that hit the 30% DD gate
    bars_total: int


# ── Core walk-forward engine ──────────────────────────────────────────────

def walk_forward(
    spec: StrategySpec,
    data: dict[str, list[dict]],
    cost_bps: int = COST_BPS_DEFAULT,
) -> dict[str, BacktestResult]:
    """
    Run walk-forward backtests for all symbols in data (or spec.symbols if set).

    Returns dict[symbol] → BacktestResult.

    Each symbol's bars must be sorted ascending by timestamp and have at
    least (in_sample_bars + out_sample_bars) bars; shorter series are skipped.
    """
    symbols = spec.symbols if spec.symbols else list(data.keys())
    results: dict[str, BacktestResult] = {}

    for sym in symbols:
        bars = data.get(sym)
        if not bars:
            logger.warning("backtest: no data for %s — skipping", sym)
            continue
        min_bars = spec.in_sample_bars + spec.out_sample_bars
        if len(bars) < min_bars:
            logger.warning(
                "backtest: %s has %d bars < min %d — skipping",
                sym, len(bars), min_bars,
            )
            continue
        result = _backtest_symbol(sym, bars, spec, cost_bps)
        results[sym] = result
        logger.info(
            "backtest: %s — CAGR=%.1f%% Sharpe=%.2f MaxDD=%.1f%% "
            "HitRate=%.0f%% Trades=%d",
            sym, result.cagr, result.sharpe,
            result.max_drawdown * 100, result.hit_rate * 100,
            result.num_trades,
        )

    return results


def _backtest_symbol(
    symbol: str,
    bars: list[dict],
    spec: StrategySpec,
    cost_bps: int,
) -> BacktestResult:
    """Walk-forward backtest for a single symbol."""
    cost_per_leg = cost_bps / 10_000.0  # e.g. 0.007 per leg (0.7%)
    round_trip_cost = cost_bps / 10_000.0  # simulated full round-trip cost

    windows: list[WindowResult] = []
    equity_curve: list[float] = [1.0]  # start at 1.0 (100%)
    total_trades = 0
    total_turnover = 0.0

    step = spec.out_sample_bars
    start = spec.in_sample_bars

    i = start
    while i + step <= len(bars):
        in_sample = bars[i - spec.in_sample_bars : i]
        out_sample = bars[i : i + step]

        # Fit on in-sample
        try:
            fitted = spec.signal_fn(in_sample)
        except Exception as exc:
            logger.warning("signal_fn failed for %s window %d: %s", symbol, i, exc)
            i += step
            continue

        # Simulate out-of-sample
        window_pnl, n_trades, dd, turnover = _simulate_window(
            fitted, out_sample, spec.decide_fn, round_trip_cost
        )

        dq = dd >= HARD_DD_LIMIT
        windows.append(
            WindowResult(
                start_ts=str(out_sample[0].get("timestamp", "")),
                end_ts=str(out_sample[-1].get("timestamp", "")),
                pnl_pct=window_pnl * 100,
                num_trades=n_trades,
                max_drawdown=dd,
                disqualified=dq,
            )
        )

        # Update equity curve
        equity_curve.append(equity_curve[-1] * (1 + window_pnl))
        total_trades += n_trades
        total_turnover += turnover
        i += step

    # ── Aggregate metrics ─────────────────────────────────────────────
    if not windows:
        return BacktestResult(
            strategy_name=spec.name,
            symbol=symbol,
            cost_bps=cost_bps,
            windows=[],
            cagr=0.0, sharpe=0.0, max_drawdown=0.0,
            hit_rate=0.0, turnover_pct=0.0, total_pnl_pct=0.0,
            num_trades=0, num_dq_windows=0, bars_total=len(bars),
        )

    pnl_per_window = [w.pnl_pct / 100 for w in windows]
    total_pnl = equity_curve[-1] - 1.0

    # Annualise: assume daily bars unless bars have hourly timestamps
    bars_per_year = 252 if len(bars) > 1 and _is_daily(bars) else 365 * 24
    n_windows = len(windows)
    total_bars = n_windows * spec.out_sample_bars
    years = total_bars / bars_per_year if bars_per_year > 0 else 1.0

    cagr = (equity_curve[-1] ** (1 / max(years, 1e-6)) - 1) * 100 if years > 0 else 0.0

    pnl_arr = np.array(pnl_per_window)
    if pnl_arr.std() > 1e-9:
        sharpe = float((pnl_arr.mean() / pnl_arr.std()) * np.sqrt(bars_per_year / spec.out_sample_bars))
    else:
        sharpe = 0.0

    max_dd = _max_drawdown_from_equity(equity_curve)
    hit_rate = sum(1 for p in pnl_per_window if p > 0) / max(n_windows, 1)
    avg_turnover = (total_turnover / max(n_windows, 1)) * 100

    return BacktestResult(
        strategy_name=spec.name,
        symbol=symbol,
        cost_bps=cost_bps,
        windows=windows,
        cagr=round(cagr, 2),
        sharpe=round(sharpe, 3),
        max_drawdown=round(max_dd, 4),
        hit_rate=round(hit_rate, 3),
        turnover_pct=round(avg_turnover, 2),
        total_pnl_pct=round(total_pnl * 100, 2),
        num_trades=total_trades,
        num_dq_windows=sum(1 for w in windows if w.disqualified),
        bars_total=len(bars),
    )


def _simulate_window(
    fitted: Any,
    out_sample: list[dict],
    decide_fn: Callable[[Any, dict], Action],
    round_trip_cost: float,
) -> tuple[float, int, float, float]:
    """
    Simulate one walk-forward window.
    Returns (pnl_fraction, num_trades, max_drawdown, avg_turnover).
    """
    equity = 1.0
    peak_equity = 1.0
    max_dd = 0.0
    n_trades = 0
    total_turnover = 0.0
    in_position = False
    entry_price: float = 0.0

    for bar in out_sample:
        close = float(bar.get("close", bar.get("price", 0)))
        if close == 0:
            continue

        try:
            action = decide_fn(fitted, bar)
        except Exception as exc:
            logger.debug("decide_fn error: %s", exc)
            action = Action(ActionType.HOLD, symbol=bar.get("symbol", ""))

        if action.type == ActionType.BUY and not in_position:
            entry_price = close * (1 + round_trip_cost / 2)  # slippage on entry
            in_position = True
            n_trades += 1
            total_turnover += action.fraction

        elif action.type == ActionType.SELL and in_position:
            exit_price = close * (1 - round_trip_cost / 2)  # slippage on exit
            if entry_price > 0:
                trade_pnl = (exit_price - entry_price) / entry_price * action.fraction
                equity *= (1 + trade_pnl)
            in_position = False
            n_trades += 1
            total_turnover += action.fraction

        # Update equity for mark-to-market if in position
        if in_position and entry_price > 0:
            mark = (close - entry_price) / entry_price
            current_eq = equity * (1 + mark * action.fraction)
        else:
            current_eq = equity

        if current_eq > peak_equity:
            peak_equity = current_eq
        dd = (peak_equity - current_eq) / peak_equity if peak_equity > 0 else 0.0
        if dd > max_dd:
            max_dd = dd

    pnl = equity - 1.0
    avg_turnover = total_turnover / max(len(out_sample), 1)
    return pnl, n_trades, max_dd, avg_turnover


def _max_drawdown_from_equity(equity: list[float]) -> float:
    """Compute max drawdown from an equity curve."""
    if len(equity) < 2:
        return 0.0
    peak = equity[0]
    max_dd = 0.0
    for v in equity:
        if v > peak:
            peak = v
        dd = (peak - v) / peak if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
    return max_dd


def _is_daily(bars: list[dict]) -> bool:
    """Heuristic: check if bars are daily (vs hourly) by inspecting timestamps."""
    if len(bars) < 2:
        return True
    ts1 = bars[0].get("timestamp", "")
    ts2 = bars[1].get("timestamp", "")
    # If timestamps differ by ~24h, treat as daily
    try:
        t1 = datetime.fromisoformat(str(ts1).replace("Z", "+00:00"))
        t2 = datetime.fromisoformat(str(ts2).replace("Z", "+00:00"))
        diff_hours = abs((t2 - t1).total_seconds()) / 3600
        return diff_hours >= 20  # ≥20h gap → daily
    except Exception:
        return True  # default to daily
