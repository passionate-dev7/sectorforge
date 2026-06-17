"""
sectorforge/execute.py

TWAK swap execution adapter for SectorForge.

Reads emitted StrategySpec BUY signals and issues twak swap commands.
All trades route through TWAK — the only counted execution path per competition rules.

Usage:
  python -m sectorforge.execute --spec reports/strategy_spec.json --paper
  python -m sectorforge.execute --spec reports/strategy_spec.json --live
  python -m sectorforge.execute --spec reports/strategy_spec.json --paper --dry-run

Environment:
  No API keys needed here — TWAK handles auth internally via wallet.
  CMC_API_KEY required only if re-running the pipeline step.
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

REPORTS_DIR = Path(__file__).parent.parent / "reports"


def execute_spec(
    spec: dict,
    paper: bool = True,
    dry_run: bool = False,
) -> list[dict]:
    """
    Execute BUY signals from a StrategySpec via twak swap.

    Args:
        spec:     validated StrategySpec dict (from build_spec or loaded JSON)
        paper:    if True, append --paper flag to twak swap (no real trade)
        dry_run:  if True, print commands but do not execute them

    Returns: list of execution result dicts, one per BUY signal attempted

    TWAK swap interface (per competition rules — SPOT ONLY):
        twak swap --from USDT --to <SYMBOL> --amount <USDT_AMOUNT> [--paper]

    All trades are SPOT. No perps, no leverage, no EIP-712 direct router.
    """
    token_signals = spec.get("token_signals", [])
    buy_signals = [s for s in token_signals if s.get("action") == "BUY"]

    if not buy_signals:
        log.info("No BUY signals in spec — nothing to execute")
        return []

    portfolio_targets = spec.get("portfolio_targets", {})
    max_total_deployed = portfolio_targets.get("max_total_deployed_pct", 70.0)
    max_positions = portfolio_targets.get("max_positions", 6)
    n_buys = len(buy_signals[:max_positions])

    results: list[dict] = []
    for sig in buy_signals[:max_positions]:
        symbol = sig.get("symbol", "")
        allocation_pct = sig.get("allocation_pct", 0.0)
        confidence = sig.get("confidence", "LOW")
        sector = sig.get("sector_name", "")

        if not symbol or allocation_pct <= 0:
            log.warning("Skipping signal with missing symbol or zero allocation: %s", sig)
            continue

        # Build twak swap command
        # allocation_pct is % of portfolio; TWAK accepts --amount in USDT or --fraction of portfolio
        # Using --fraction-pct for portfolio-relative sizing (checked against TWAK docs)
        cmd = ["twak", "swap",
               "--from", "USDT",
               "--to", symbol,
               "--fraction-pct", str(round(allocation_pct, 2))]
        if paper:
            cmd.append("--paper")

        log.info(
            "Executing BUY %s | alloc=%.1f%% | confidence=%s | sector=%s%s",
            symbol, allocation_pct, confidence, sector,
            " [DRY RUN]" if dry_run else " [PAPER]" if paper else " [LIVE]",
        )

        result: dict[str, Any] = {
            "symbol": symbol,
            "allocation_pct": allocation_pct,
            "confidence": confidence,
            "sector_name": sector,
            "command": " ".join(cmd),
            "paper": paper,
            "dry_run": dry_run,
            "momentum_7d": sig.get("momentum_7d", 0.0),
            "momentum_24h": sig.get("momentum_24h", 0.0),
            "rationale": sig.get("rationale", ""),
        }

        if dry_run:
            result["status"] = "dry_run"
            result["stdout"] = None
            result["stderr"] = None
            result["returncode"] = None
            print(f"  [DRY RUN] {' '.join(cmd)}")
        else:
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                result["status"] = "ok" if proc.returncode == 0 else "error"
                result["stdout"] = proc.stdout.strip()
                result["stderr"] = proc.stderr.strip()
                result["returncode"] = proc.returncode
                if proc.returncode != 0:
                    log.error(
                        "twak swap failed for %s (rc=%d): %s",
                        symbol, proc.returncode, proc.stderr.strip()
                    )
                else:
                    log.info("twak swap OK for %s: %s", symbol, proc.stdout.strip()[:120])
            except FileNotFoundError:
                log.error("twak CLI not found — install TWAK and ensure it is on PATH")
                result["status"] = "error"
                result["stdout"] = None
                result["stderr"] = "twak CLI not found"
                result["returncode"] = -1
            except subprocess.TimeoutExpired:
                log.error("twak swap timed out for %s", symbol)
                result["status"] = "error"
                result["stdout"] = None
                result["stderr"] = "timeout"
                result["returncode"] = -1
            except Exception as exc:
                log.error("twak swap exception for %s: %s", symbol, exc)
                result["status"] = "error"
                result["stdout"] = None
                result["stderr"] = str(exc)
                result["returncode"] = -1

        results.append(result)

    return results


def execute_from_spec_file(
    spec_path: Path | str | None = None,
    paper: bool = True,
    dry_run: bool = False,
) -> list[dict]:
    """
    Load StrategySpec from JSON file and execute BUY signals.

    Args:
        spec_path: path to strategy_spec.json (defaults to reports/strategy_spec.json)
        paper:     paper mode flag
        dry_run:   if True, print commands without running

    Returns: execution results list
    """
    if spec_path is None:
        spec_path = REPORTS_DIR / "strategy_spec.json"
    spec_path = Path(spec_path)
    if not spec_path.exists():
        raise FileNotFoundError(
            f"StrategySpec not found at {spec_path}. "
            "Run `python -m sectorforge.run` first to generate it."
        )
    with open(spec_path) as f:
        spec = json.load(f)
    log.info("Loaded StrategySpec from %s (generated_at=%s)", spec_path, spec.get("generated_at"))
    return execute_spec(spec, paper=paper, dry_run=dry_run)


# ── CLI entrypoint ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    import os

    _BUILD_ENV = Path(__file__).parent.parent.parent.parent / ".env"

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

    parser = argparse.ArgumentParser(
        description="SectorForge TWAK Execution Adapter — execute BUY signals via twak swap"
    )
    parser.add_argument(
        "--spec", type=str, default=None,
        help="Path to strategy_spec.json (default: reports/strategy_spec.json)"
    )
    parser.add_argument(
        "--paper", action="store_true", default=True,
        help="Paper mode — no real trades (default: True)"
    )
    parser.add_argument(
        "--live", action="store_true", default=False,
        help="Live mode — real trades via TWAK (overrides --paper)"
    )
    parser.add_argument(
        "--dry-run", action="store_true", default=False,
        help="Print commands without executing (implies paper)"
    )
    args = parser.parse_args()

    is_paper = not args.live
    results = execute_from_spec_file(
        spec_path=args.spec,
        paper=is_paper,
        dry_run=args.dry_run,
    )

    print(f"\n[ SectorForge Execute ] {len(results)} signals processed:")
    for r in results:
        status_icon = "OK" if r["status"] in ("ok", "dry_run") else "ERR"
        print(
            f"  [{status_icon}] {r['symbol']:<8} alloc={r['allocation_pct']:.1f}% "
            f"conf={r['confidence']:<6} mode={'DRY' if r['dry_run'] else 'PAPER' if r['paper'] else 'LIVE'}"
        )
        if r.get("stdout"):
            print(f"        stdout: {r['stdout'][:100]}")
        if r.get("status") == "error" and r.get("stderr"):
            print(f"        error:  {r['stderr'][:100]}")
