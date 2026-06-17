"""
sectorforge/loop.py

Production loop runner for SectorForge.

Cycle on each interval:
  1. Collect today's CMC category snapshot (rolling history)
  2. Refresh live sector signal via run_sectorforge_pipeline()
  3. Append cycle result to domains/sectorforge/metrics/loop.jsonl

Usage:
  python -m sectorforge.loop                   # run forever, 1h interval
  python -m sectorforge.loop --interval 1800   # 30-minute interval
  python -m sectorforge.loop --max-runs 1      # single run (useful for cron)
"""
from __future__ import annotations

import json
import logging
import os
import signal
import time
from datetime import datetime, date, timezone
from pathlib import Path
from dataclasses import dataclass, field
from typing import List

log = logging.getLogger(__name__)


# ── Portfolio tracking ────────────────────────────────────────────────────────

@dataclass
class PortfolioLedger:
    """
    Records deposits and hourly USD snapshots for accurate return computation
    and peak-to-trough drawdown tracking (30% peak-to-trough = DQ).
    """
    deposits: List[dict] = field(default_factory=list)
    equity_timeseries: List[dict] = field(default_factory=list)
    _peak_usd: float = field(default=0.0)

    def record_deposit(self, usd_amount: float) -> None:
        self.deposits.append({
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event_type": "DEPOSIT",
            "usd_amount": usd_amount,
        })

    def record_equity_snapshot(self, usd_value: float) -> dict:
        """
        Record hourly USD portfolio value. Compute and return drawdown metrics.
        Returns {"peak_usd", "current_usd", "drawdown_pct", "dq_risk"}.
        """
        now_str = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if usd_value > self._peak_usd:
            self._peak_usd = usd_value
        drawdown_pct = (
            (self._peak_usd - usd_value) / self._peak_usd
            if self._peak_usd > 0 else 0.0
        )
        snapshot = {
            "timestamp": now_str,
            "usd_value": usd_value,
            "peak_usd": self._peak_usd,
            "drawdown_pct": round(drawdown_pct, 4),
            "dq_risk": drawdown_pct >= 0.25,  # 25% internal gate (5% buffer before 30% DQ)
        }
        self.equity_timeseries.append(snapshot)
        return snapshot

    def competition_return(self) -> float:
        """
        Return as (final_usd - sum_deposits) / start_usd.
        Returns 0.0 if no equity recorded.
        """
        if not self.equity_timeseries:
            return 0.0
        total_deposited = sum(d["usd_amount"] for d in self.deposits)
        if total_deposited <= 0:
            return 0.0
        final_usd = self.equity_timeseries[-1]["usd_value"]
        return (final_usd - total_deposited) / total_deposited


@dataclass
class DailyTradeTracker:
    """
    Tracks mandatory 1 BUY + 1 SELL per UTC calendar day.
    Competition rules: "1 trade/day" = a buy AND a sell (UTC).
    """
    _date_bought: dict = field(default_factory=dict)   # {date: bool}
    _date_sold: dict = field(default_factory=dict)     # {date: bool}

    def _today(self) -> date:
        return datetime.now(timezone.utc).date()

    def record_buy(self) -> None:
        self._date_bought[self._today()] = True

    def record_sell(self) -> None:
        self._date_sold[self._today()] = True

    def bought_today(self) -> bool:
        return self._date_bought.get(self._today(), False)

    def sold_today(self) -> bool:
        return self._date_sold.get(self._today(), False)

    def mandatory_trade_needed(self) -> bool:
        """
        Returns True if approaching end-of-day (>= 23:00 UTC) and
        have not completed both a buy and a sell today.
        """
        now_utc = datetime.now(timezone.utc)
        if now_utc.hour >= 23:
            return not (self.bought_today() and self.sold_today())
        return False

    def to_dict(self) -> dict:
        today = self._today()
        return {
            "today_utc": today.isoformat(),
            "bought_today": self.bought_today(),
            "sold_today": self.sold_today(),
            "mandatory_trade_needed": self.mandatory_trade_needed(),
        }


# ── Module-level singletons ───────────────────────────────────────────────────

_portfolio_ledger = PortfolioLedger()
_daily_tracker = DailyTradeTracker()

# ── Module-level imports for mockability ──────────────────────────────────────
# Import at module level so tests can patch sectorforge.loop.collect_once etc.
from sectorforge.collect import collect_once  # noqa: E402
from sectorforge.pipeline import run_sectorforge_pipeline  # noqa: E402

# ── Paths ─────────────────────────────────────────────────────────────────────

_BUILD_ENV = Path(__file__).parent.parent.parent.parent / ".env"

LOOP_METRICS_FILE = (
    Path(__file__).parent.parent.parent.parent
    / "domains"
    / "sectorforge"
    / "metrics"
    / "loop.jsonl"
)
LOOP_METRICS_FILE.parent.mkdir(parents=True, exist_ok=True)


def _load_env(p: Path) -> None:
    if not p.exists():
        return
    with open(p) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip()
            v = v.strip()
            if v and len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
                v = v[1:-1]
            if k and k not in os.environ:
                os.environ[k] = v


# ── Cycle ─────────────────────────────────────────────────────────────────────


def run_loop_cycle(
    portfolio_ledger: PortfolioLedger | None = None,
    daily_tracker: DailyTradeTracker | None = None,
) -> dict:
    """
    Run one SectorForge cycle:
      1. collect_once() — append today's CMC snapshot
      2. run_sectorforge_pipeline() — refresh live signal
      3. Record hourly equity snapshot and check drawdown gate
      4. Check daily trade compliance (1 buy + 1 sell per UTC day)
      5. Build and return CycleResult dict

    Args:
        portfolio_ledger: PortfolioLedger instance (uses module singleton if None)
        daily_tracker: DailyTradeTracker instance (uses module singleton if None)

    Returns:
        {
            "ok": bool,
            "timestamp": str (ISO),
            "fear_greed": int | None,
            "regime": str | None,
            "top_sectors": list[str],
            "buy_signals": list[str],
            "drawdown": dict | None,
            "daily_trade_status": dict,
            "error": str | None,
        }
    """
    ledger = portfolio_ledger if portfolio_ledger is not None else _portfolio_ledger
    tracker = daily_tracker if daily_tracker is not None else _daily_tracker
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Step 1: collect snapshot (non-blocking — failures don't abort cycle)
    try:
        collect_once()
    except Exception as exc:
        log.warning("collect_once failed (non-fatal): %s", exc)

    # Step 2: refresh live signal
    try:
        spec = run_sectorforge_pipeline(use_llm=False, fetch_tokens=True)

        regime_dict = spec.get("regime", {})
        fg_value = regime_dict.get("fear_greed_value")
        regime_label = regime_dict.get("fear_greed_label")

        top_sectors = [
            sc["name"]
            for sc in spec.get("sector_scores", [])
            if sc.get("selected")
        ]
        buy_signals = [
            s["symbol"]
            for s in spec.get("token_signals", [])
            if s.get("action") == "BUY"
        ]

        # Step 3: Record equity snapshot (portfolio USD value from TWAK if available)
        # In live mode, fetch from TWAK balance API; here we emit a placeholder
        # that the live executor must replace with actual portfolio USD value.
        drawdown_snapshot = None
        try:
            portfolio_usd = _fetch_portfolio_usd_value()
            if portfolio_usd is not None and portfolio_usd > 0:
                drawdown_snapshot = ledger.record_equity_snapshot(portfolio_usd)
                if drawdown_snapshot.get("dq_risk"):
                    log.warning(
                        "DQ RISK: portfolio drawdown %.1f%% >= 25%% internal gate "
                        "(30%% = instant DQ). Consider reducing positions.",
                        drawdown_snapshot["drawdown_pct"] * 100,
                    )
        except Exception as exc:
            log.warning("Portfolio USD fetch failed (non-fatal): %s", exc)

        # Step 4: Daily trade compliance check
        daily_status = tracker.to_dict()
        if tracker.mandatory_trade_needed():
            log.warning(
                "MANDATORY TRADE NEEDED: approaching 23:00 UTC without completing "
                "1 buy + 1 sell today. Emitting compliance alert."
            )

        return {
            "ok": True,
            "timestamp": timestamp,
            "fear_greed": fg_value,
            "regime": regime_label,
            "top_sectors": top_sectors,
            "buy_signals": buy_signals,
            "drawdown": drawdown_snapshot,
            "daily_trade_status": daily_status,
            "error": None,
        }

    except Exception as exc:
        log.error("run_loop_cycle pipeline error: %s", exc)
        return {
            "ok": False,
            "timestamp": timestamp,
            "fear_greed": None,
            "regime": None,
            "top_sectors": [],
            "buy_signals": [],
            "drawdown": None,
            "daily_trade_status": tracker.to_dict(),
            "error": str(exc),
        }


def _fetch_portfolio_usd_value() -> float | None:
    """
    Fetch live portfolio USD value from TWAK balance API.
    Returns None if TWAK is not configured or unavailable.

    In production, this calls `twak balance --json` via subprocess.
    The subprocess call is non-blocking and times out after 10s.
    """
    import subprocess
    try:
        result = subprocess.run(
            ["twak", "balance", "--json"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            data = json.loads(result.stdout.strip())
            # twak balance --json returns {"usd_total": 1234.56, ...}
            usd_total = data.get("usd_total") or data.get("total_usd") or data.get("balance_usd")
            if usd_total is not None:
                return float(usd_total)
    except FileNotFoundError:
        log.debug("twak CLI not found — portfolio USD tracking inactive")
    except subprocess.TimeoutExpired:
        log.warning("twak balance timed out — skipping equity snapshot this cycle")
    except Exception as exc:
        log.warning("twak balance failed (%s) — skipping equity snapshot", exc)
    return None


# ── Loop runner ───────────────────────────────────────────────────────────────

_STOP = False


def _handle_signal(sig: int, frame: object) -> None:
    global _STOP
    log.info("Received signal %d — stopping loop after current cycle", sig)
    _STOP = True


def run_loop(
    interval_s: int = 3600,
    max_runs: int | None = None,
    metrics_file: Path | None = None,
) -> None:
    """
    Run SectorForge cycle on an interval.

    Args:
        interval_s:   seconds between cycles (default 3600 = 1h)
        max_runs:     stop after N cycles; None = run forever
        metrics_file: override loop.jsonl path (for tests)
    """
    global _STOP
    _STOP = False

    log_file = metrics_file if metrics_file is not None else LOOP_METRICS_FILE
    log_file.parent.mkdir(parents=True, exist_ok=True)

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    run_n = 0
    while not _STOP:
        run_n += 1
        result = run_loop_cycle()

        # Append to loop.jsonl
        try:
            with open(log_file, "a") as f:
                f.write(json.dumps(result) + "\n")
        except Exception as exc:
            log.error("Failed to write loop.jsonl: %s", exc)

        # Console summary
        sectors_str = ",".join(result.get("top_sectors", [])) or "none"
        buys_str = ",".join(result.get("buy_signals", [])) or "none"
        fg = result.get("fear_greed", "?")
        status = "ok" if result.get("ok") else f"err={result.get('error', '?')[:40]}"
        print(
            f"cycle {run_n} | {status} | "
            f"sectors=[{sectors_str}] | buys=[{buys_str}] | F&G={fg}"
        )

        if max_runs is not None and run_n >= max_runs:
            break

        if not _STOP:
            try:
                time.sleep(interval_s)
            except KeyboardInterrupt:
                break

    log.info("Loop stopped after %d cycles", run_n)


# ── CLI entrypoint ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    import logging as _logging

    _logging.basicConfig(
        level=_logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    _load_env(_BUILD_ENV)

    parser = argparse.ArgumentParser(description="SectorForge loop runner")
    parser.add_argument(
        "--interval", type=int, default=3600, help="Seconds between cycles (default 3600)"
    )
    parser.add_argument(
        "--max-runs", type=int, default=None, help="Max cycles (default: run forever)"
    )
    args = parser.parse_args()

    if not os.environ.get("CMC_API_KEY"):
        print("ERROR: CMC_API_KEY not set. Add it to build/.env")
        raise SystemExit(1)

    run_loop(interval_s=args.interval, max_runs=args.max_runs)
