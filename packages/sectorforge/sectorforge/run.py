"""
sectorforge/run.py

Entrypoint: python -m sectorforge.run

Fetches real CMC category data, runs the SectorForge pipeline, emits
StrategySpec JSON, and runs the walk-forward backtest on CoinGecko OHLCV.

Usage:
  python -m sectorforge.run                       # live signal + backtest
  python -m sectorforge.run --signal-only         # live signal only (faster)
  python -m sectorforge.run --backtest-only       # historical backtest only
  python -m sectorforge.run --fg-override 35      # override F&G value
  python -m sectorforge.run --no-llm              # skip LLM rationale
  python -m sectorforge.run --days 180            # backtest window (default 365)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# ── Environment loader (from build/.env) ────────────────────────────────────
_BUILD_ENV = Path(__file__).parent.parent.parent.parent / ".env"
if not _BUILD_ENV.exists():
    _BUILD_ENV = Path(__file__).parent.parent.parent.parent.parent / ".env"

def _load_env(p: Path) -> None:
    if not p.exists():
        return
    with open(p) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip(); v = v.strip()
            if v and len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
                v = v[1:-1]
            if k and k not in os.environ:
                os.environ[k] = v

_load_env(_BUILD_ENV)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("sectorforge.run")

REPORTS_DIR = Path(__file__).parent.parent / "reports"
REPORTS_DIR.mkdir(parents=True, exist_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="SectorForge: CMC Sector Rotation Strategy Skill"
    )
    parser.add_argument(
        "--signal-only",   action="store_true",
        help="Run live signal only, skip backtest"
    )
    parser.add_argument(
        "--backtest-only", action="store_true",
        help="Run backtest only, skip live signal"
    )
    parser.add_argument(
        "--fg-override",   type=int, default=None,
        help="Override Fear & Greed value (0-100)"
    )
    parser.add_argument(
        "--no-llm",        action="store_true",
        help="Skip LLM rationale generation (faster, fully deterministic)"
    )
    parser.add_argument(
        "--days",          type=int, default=365,
        help="Historical days for backtest OHLCV (default 365)"
    )
    parser.add_argument(
        "--max-categories", type=int, default=60,
        help="Max CMC categories to fetch (default 60)"
    )
    args = parser.parse_args()

    if not os.environ.get("CMC_API_KEY"):
        print("ERROR: CMC_API_KEY not set. Add it to build/.env")
        sys.exit(1)

    # ── Live Signal ───────────────────────────────────────────────────────────
    spec: dict | None = None
    if not args.backtest_only:
        print("\n[ SectorForge ] Fetching live CMC sector data and computing signals...")

        from sectorforge.pipeline import run_sectorforge_pipeline

        spec = run_sectorforge_pipeline(
            fg_override=args.fg_override,
            max_categories=args.max_categories,
            fetch_tokens=True,
            use_llm=(not args.no_llm),
        )

        spec_path = REPORTS_DIR / "strategy_spec.json"
        with open(spec_path, "w") as f:
            json.dump(spec, f, indent=2)

        print(f"\n[ SectorForge ] StrategySpec emitted → {spec_path}")
        regime = spec.get("regime", {})
        print(
            f"  Regime: {regime.get('fear_greed_label')} "
            f"(F&G={regime.get('fear_greed_value')}, "
            f"mode={regime.get('regime_mode')})"
        )

        selected = [
            sc for sc in spec.get("sector_scores", []) if sc.get("selected")
        ]
        print(f"  Selected sectors ({len(selected)}):")
        for sc in selected:
            print(
                f"    {sc['name']:<30} "
                f"score={sc['sector_score']:+.2f}  "
                f"ROC7d={sc['roc_7d']:+.1f}%  "
                f"vol=${sc['volume_24h']:,.0f}"
            )

        signals = spec.get("token_signals", [])
        buy_sigs = [s for s in signals if s.get("action") == "BUY"]
        print(f"\n  Token signals: {len(signals)} total, {len(buy_sigs)} BUY")
        for sig in buy_sigs:
            print(
                f"    {sig['symbol']:<8} "
                f"sector={sig['sector_name']:<20} "
                f"score={sig['token_score']:+.2f}  "
                f"7d={sig['momentum_7d']:+.1f}%  "
                f"alloc={sig['allocation_pct']:.1f}%  "
                f"({sig['confidence']})"
            )

    # ── Walk-Forward Backtest ─────────────────────────────────────────────────
    if not args.signal_only:
        print(f"\n[ SectorForge ] Running walk-forward backtest ({args.days} days)...")

        from sectorforge.data.cmc_fetcher import fetch_ohlcv_batch
        from sectorforge.data.universe import load_universe, FALLBACK_SECTOR_MAP
        from sectorforge.backtest.engine import run_sectorforge_backtest
        from sectorforge.backtest.report import write_report

        universe = load_universe()
        symbols  = list(universe.keys())[:20]  # limit to 20 for speed on first run

        print(f"  Fetching CoinGecko OHLCV for {len(symbols)} symbols...")
        ohlcv_data = fetch_ohlcv_batch(symbols, days=args.days, verbose=True)

        symbols_with_data = {s: d for s, d in ohlcv_data.items() if len(d) >= 120}
        if not symbols_with_data:
            print(
                "\n[ SectorForge ] WARNING: No symbols returned >= 120 bars from CoinGecko."
                "\n  CoinGecko free tier may be rate-limited. Report will reflect data gap."
                "\n  Backtest will be populated on next run when cache is warm."
            )
            backtest_results = {
                "error":           "insufficient_data",
                "per_symbol":      {},
                "symbols_tested":  0,
                "note": (
                    "CoinGecko rate limit or data gap. Re-run after waiting ~60s. "
                    "Data caches for 12h once fetched successfully."
                ),
            }
        else:
            fg_val = (
                args.fg_override
                if args.fg_override is not None
                else (spec["regime"]["fear_greed_value"] if spec else 50)
            )
            backtest_results = run_sectorforge_backtest(
                ohlcv_data=symbols_with_data,
                sector_map=FALLBACK_SECTOR_MAP,
                fg_value=fg_val,
                cost_bps=140,
                verbose=True,
            )

            agg = backtest_results.get("per_symbol", {})
            if agg:
                cagrs   = [v["cagr"]   for v in agg.values()]
                sharpes = [v["sharpe"] for v in agg.values()]
                import numpy as np
                print(f"\n[ SectorForge ] Walk-Forward Summary:")
                print(f"  Symbols tested:  {len(agg)}")
                print(f"  Mean CAGR:       {np.mean(cagrs):+.1f}%")
                print(f"  Mean Sharpe:     {np.mean(sharpes):.2f}")
                print(f"  Edge confirmed:  {backtest_results.get('edge_confirmed', False)}")

        json_path, md_path = write_report(
            backtest_results=backtest_results,
            spec=spec,
            cost_bps=140,
        )
        print(f"\n  Report: {json_path}")
        print(f"  Summary: {md_path}")

        # Attach backtest ref to spec
        if spec and backtest_results.get("per_symbol"):
            per_sym = backtest_results["per_symbol"]
            import numpy as np
            cagrs   = [v["cagr"]   for v in per_sym.values()]
            sharpes = [v["sharpe"] for v in per_sym.values()]
            max_dds = [v["max_drawdown"] for v in per_sym.values()]
            hits    = [v["hit_rate"]     for v in per_sym.values()]
            backtest_ref = {
                "strategy_id":          "sectorforge-v1",
                "oos_sharpe":           round(float(np.mean(sharpes)), 3),
                "oos_cagr_pct":         round(float(np.mean(cagrs)), 2),
                "oos_max_dd_pct":       round(float(np.mean(max_dds)) * 100, 2),
                "oos_hit_rate_pct":     round(float(np.mean(hits)) * 100, 2),
                "walk_forward_periods": len(per_sym),
                "backtest_report_path": "reports/walk_forward_report.json",
            }
            spec["backtest_reference"] = backtest_ref
            spec_path = REPORTS_DIR / "strategy_spec.json"
            with open(spec_path, "w") as f:
                json.dump(spec, f, indent=2)
            print(f"\n[ SectorForge ] StrategySpec updated with backtest reference → {spec_path}")

    print("\n[ SectorForge ] Done.")


if __name__ == "__main__":
    main()
