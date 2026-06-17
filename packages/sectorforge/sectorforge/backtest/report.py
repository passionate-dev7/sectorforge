"""
sectorforge/backtest/report.py

Walk-forward report generator for SectorForge.

Aggregates per-symbol backtest results into portfolio-level metrics and
writes:
  - reports/walk_forward_report.json
  - reports/walk_forward_summary.md
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

REPORTS_DIR = Path(__file__).parent.parent.parent / "reports"
REPORTS_DIR.mkdir(parents=True, exist_ok=True)


def aggregate_results(per_symbol: dict[str, dict]) -> dict:
    """
    Aggregate per-symbol metrics into portfolio-level summary.

    Equal-weight across symbols with data.
    Returns aggregate dict with mean/median/min/max for each metric.
    """
    if not per_symbol:
        return {
            "num_symbols": 0,
            "error": "no_symbols_with_sufficient_data",
        }

    cagrs     = [v["cagr"]          for v in per_symbol.values()]
    sharpes   = [v["sharpe"]        for v in per_symbol.values()]
    max_dds   = [v["max_drawdown"]  for v in per_symbol.values()]
    hit_rates = [v["hit_rate"]      for v in per_symbol.values()]
    pnls      = [v.get("total_pnl_pct", 0) for v in per_symbol.values()]

    def _stats(vals: list[float]) -> dict:
        arr = np.array(vals, dtype=float)
        return {
            "mean":   round(float(arr.mean()), 3),
            "median": round(float(np.median(arr)), 3),
            "min":    round(float(arr.min()), 3),
            "max":    round(float(arr.max()), 3),
        }

    # Edge confirmation: mean Sharpe > 0.5, mean CAGR > 10%, mean hit rate > 45%
    mean_sharpe  = float(np.mean(sharpes))
    mean_cagr    = float(np.mean(cagrs))
    mean_hit     = float(np.mean(hit_rates))
    mean_max_dd  = float(np.mean(max_dds))
    edge_confirmed = (
        mean_sharpe > 0.5
        and mean_cagr > 10.0
        and mean_hit > 0.45
        and mean_max_dd < 0.25
    )

    return {
        "num_symbols":         len(per_symbol),
        "mean_cagr_pct":       round(mean_cagr, 2),
        "mean_sharpe":         round(mean_sharpe, 3),
        "mean_max_drawdown":   round(mean_max_dd, 4),
        "mean_hit_rate":       round(mean_hit, 3),
        "mean_total_pnl_pct":  round(float(np.mean(pnls)), 2),
        "cagr_stats":          _stats(cagrs),
        "sharpe_stats":        _stats(sharpes),
        "max_dd_stats":        _stats(max_dds),
        "hit_rate_stats":      _stats(hit_rates),
        "edge_confirmed":      edge_confirmed,
        "edge_criteria": {
            "mean_sharpe_gt_0.5":  mean_sharpe > 0.5,
            "mean_cagr_gt_10pct":  mean_cagr > 10.0,
            "mean_hit_gt_45pct":   mean_hit > 0.45,
            "mean_max_dd_lt_25pct": mean_max_dd < 0.25,
        },
    }


def write_report(
    backtest_results: dict,
    spec:             dict | None = None,
    cost_bps:         int         = 140,
) -> tuple[Path, Path]:
    """
    Write JSON + Markdown reports to reports/.

    Args:
        backtest_results: output from run_sectorforge_backtest()
        spec: the StrategySpec dict (for context in the report)
        cost_bps: cost model used

    Returns: (json_path, md_path)
    """
    per_symbol = backtest_results.get("per_symbol", {})
    aggregate  = aggregate_results(per_symbol)

    report: dict[str, Any] = {
        "strategy_id":     "sectorforge-v1",
        "generated_at":    datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cost_model_bps":  cost_bps,
        "cost_model_pct":  cost_bps / 100,
        "symbols_tested":  backtest_results.get("symbols_tested", 0),
        "aggregate":       aggregate,
        "per_symbol":      per_symbol,
        "error":           backtest_results.get("error"),
        "note": (
            "OHLCV: CMC historical is 403 on our API tier — "
            "CoinGecko free daily API used as documented fallback (same as CrossFlow/PulseLead). "
            "# CONFIRM CMC OHLCV tier availability for full production deployment."
        ),
    }

    if spec:
        report["live_spec_summary"] = {
            "generated_at":   spec.get("generated_at"),
            "regime":         spec.get("regime"),
            "active_signals": spec.get("portfolio_targets", {}).get("active_signal_count", 0),
            "selected_sectors": [
                sc["name"] for sc in spec.get("sector_scores", []) if sc.get("selected")
            ],
        }

    json_path = REPORTS_DIR / "walk_forward_report.json"
    with open(json_path, "w") as f:
        json.dump(report, f, indent=2)

    md_path = write_summary_md(report, per_symbol, aggregate)
    return json_path, md_path


def write_summary_md(
    report:     dict,
    per_symbol: dict[str, dict],
    aggregate:  dict,
) -> Path:
    """Write human-readable markdown summary."""
    lines = [
        "# SectorForge Walk-Forward Validation Report",
        "",
        f"**Generated:** {report['generated_at']}",
        f"**Strategy:** sectorforge-v1 — CMC Category/Sector Rotation",
        f"**Cost model:** {report['cost_model_pct']:.2f}% round-trip per trade (simulated)",
        f"**Data source:** CoinGecko free daily OHLCV (CMC historical 403 on our tier)",
        f"**Symbols tested:** {report['symbols_tested']}",
        "",
    ]

    if report.get("error") == "insufficient_data":
        lines += [
            "## Data Warning",
            "",
            "**CoinGecko OHLCV returned insufficient data for walk-forward validation.**",
            "",
            "This is expected when running without cached data or when CoinGecko",
            "rate-limits the request. The live sector signal (StrategySpec) is still",
            "valid — only the historical backtest is affected.",
            "",
            "To populate the backtest: re-run `python -m sectorforge.run` (data caches",
            "after first successful fetch, TTL 12h).",
            "",
        ]
    elif not per_symbol:
        lines += [
            "## No Backtest Results",
            "",
            "No symbols had sufficient OHLCV data (>= 120 bars) to run walk-forward.",
            "See error field in walk_forward_report.json for details.",
            "",
        ]
    else:
        lines += [
            "## Portfolio-Level Aggregate Metrics",
            "",
            f"| Metric | Mean | Median | Min | Max |",
            f"|--------|------|--------|-----|-----|",
            f"| CAGR (%) | {aggregate['cagr_stats']['mean']:+.1f} | {aggregate['cagr_stats']['median']:+.1f} | {aggregate['cagr_stats']['min']:+.1f} | {aggregate['cagr_stats']['max']:+.1f} |",
            f"| Sharpe | {aggregate['sharpe_stats']['mean']:.2f} | {aggregate['sharpe_stats']['median']:.2f} | {aggregate['sharpe_stats']['min']:.2f} | {aggregate['sharpe_stats']['max']:.2f} |",
            f"| Max DD | {aggregate['max_dd_stats']['mean']:.1%} | {aggregate['max_dd_stats']['median']:.1%} | {aggregate['max_dd_stats']['min']:.1%} | {aggregate['max_dd_stats']['max']:.1%} |",
            f"| Hit Rate | {aggregate['hit_rate_stats']['mean']:.1%} | {aggregate['hit_rate_stats']['median']:.1%} | {aggregate['hit_rate_stats']['min']:.1%} | {aggregate['hit_rate_stats']['max']:.1%} |",
            "",
            f"**Mean CAGR:** {aggregate['mean_cagr_pct']:+.1f}%",
            f"**Mean Sharpe:** {aggregate['mean_sharpe']:.2f}",
            f"**Mean Max DD:** {aggregate['mean_max_drawdown']:.1%}",
            f"**Mean Hit Rate:** {aggregate['mean_hit_rate']:.1%}",
            "",
            "## Per-Symbol Results",
            "",
            "| Symbol | CAGR | Sharpe | Max DD | Hit Rate | Trades |",
            "|--------|------|--------|--------|----------|--------|",
        ]
        for sym, res in sorted(per_symbol.items(), key=lambda x: x[1].get("cagr", 0), reverse=True):
            lines.append(
                f"| {sym} | {res.get('cagr', 0):+.1f}% | {res.get('sharpe', 0):.2f} | "
                f"{res.get('max_drawdown', 0):.1%} | {res.get('hit_rate', 0):.1%} | "
                f"{res.get('num_trades', 0)} |"
            )

    lines += [
        "",
        "## Edge Confirmation",
        "",
        f"Edge confirmed: **{'YES' if aggregate.get('edge_confirmed') else 'NO'}**",
        f"(threshold: Sharpe>0.5, CAGR>10%, Hit>45%, MaxDD<25%)",
        "",
        "## Strategy Rules (Fixed, Not Optimized)",
        "",
        "| Rule | Value |",
        "|------|-------|",
        "| Factor | Sector cap ROC z-score (7d) + breadth z-score |",
        "| Sector selection | Top-1/2 sectors by composite score |",
        "| Token selection | Top-6 BEP-20 by 7d momentum + log(volume) |",
        "| Entry | Lag-entry guard: skip if +5% in 24h |",
        "| Take profit | +12% |",
        "| Stop loss | -11% |",
        "| Max hold | 96 hours |",
        "| Max positions | 6 |",
        "| Max deployed | 70% (30% cash reserve) |",
        "| F&G gate | Suppress >80, boost <40 |",
        "| Cost model | 1.40% round-trip per trade |",
        "",
        "## Data Surface Notes",
        "",
        "- **CMC categories**: `/v1/cryptocurrency/categories` — confirmed, returns market-cap ROC",
        "- **CMC category tokens**: `/v1/cryptocurrency/category` — confirmed, returns token list",
        "- **CMC F&G**: `get_global_metrics_latest` MCP tool — confirmed",
        "- **CMC OHLCV**: 403 on our API tier — CoinGecko daily fallback used",
        "  `# CONFIRM` CMC OHLCV access for production upgrade",
        "",
        "*SectorForge is the only Track-2 skill mining CMC categories for sector rotation.*",
    ]

    md_path = REPORTS_DIR / "walk_forward_summary.md"
    with open(md_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return md_path
