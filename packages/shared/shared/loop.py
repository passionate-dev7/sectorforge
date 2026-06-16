"""
shared/loop.py — reusable loop-engineer runner.

The loop substrate every Track-1 agent schedules its work on:
    trigger → run cycle → verify → log → repeat

Design principles:
- Pure-stdlib scheduling (no APScheduler / asyncio; no external deps).
- Deterministic and unit-testable: inject a clock/sleep callable.
- Survives crashes: persists LoopState to loop_state.json before and after each run.
- Honors a drawdown_guard kill-switch: if the guard returns True, loop exits cleanly.
- Optional jitter: sleep(interval ± jitter) so N agents don't fire at the same second.
- Graceful SIGINT/SIGTERM: sets a flag and exits cleanly at the next sleep boundary.
- Single-run mode: run_once(cycle, cfg) for cron / test invocations.
- Appends each run to loop.jsonl (JSONL) + a Timeline line in domains/<domain>/README.md.

All file I/O is under domains/<domain>/metrics/ (same root as logbook.py).
"""
from __future__ import annotations

import json
import logging
import os
import signal
import time
import random
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Any

logger = logging.getLogger(__name__)

# Root locator — same pattern as logbook.py
_HERE = Path(__file__).parent          # packages/shared/shared/
_BUILD_ROOT = _HERE.parent.parent.parent  # build/


def _domains_root() -> Path:
    """Locate build/domains/ — walk up from package root."""
    candidate = _BUILD_ROOT / "domains"
    if candidate.is_dir():
        return candidate
    here = Path.cwd()
    for _ in range(5):
        p = here / "domains"
        if p.is_dir():
            return p
        here = here.parent
    raise FileNotFoundError(
        "domains/ directory not found. Run from build/ or a subdirectory."
    )


# ── Data classes ────────────────────────────────────────────────────────────

@dataclass
class LoopConfig:
    """
    Configuration for a run_loop / run_once invocation.

    Args:
        domain:         Domain name (e.g. "aegis"). Used for file paths.
        interval_s:     Seconds between cycle starts (wall-clock, not cycle duration).
        max_runs:       Stop after this many successful cycles (None = run forever).
        jitter_s:       Add ±jitter_s random offset to each sleep so parallel agents
                        don't fire at exactly the same second. Default 0 (no jitter).
        drawdown_guard: Callable() → bool. If it returns True, loop exits immediately.
                        Called once per cycle before sleeping. Default None (disabled).
    """
    domain: str
    interval_s: float
    max_runs: Optional[int] = None
    jitter_s: float = 0.0
    drawdown_guard: Optional[Callable[[], bool]] = None


@dataclass
class LoopState:
    """
    Persistent loop state — saved to loop_state.json after every cycle.
    On restart the loop reads this to resume from where it left off.
    """
    domain: str
    runs_completed: int = 0
    runs_failed: int = 0
    last_run_ts: Optional[str] = None       # ISO8601 UTC
    last_run_ok: Optional[bool] = None
    last_summary: str = ""
    extra: dict = field(default_factory=dict)  # domain-specific carry-over

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "LoopState":
        return cls(
            domain=d.get("domain", ""),
            runs_completed=int(d.get("runs_completed", 0)),
            runs_failed=int(d.get("runs_failed", 0)),
            last_run_ts=d.get("last_run_ts"),
            last_run_ok=d.get("last_run_ok"),
            last_summary=d.get("last_summary", ""),
            extra=d.get("extra", {}),
        )


@dataclass
class CycleResult:
    """
    Return value of a cycle callable.

    Args:
        ok:       True if the cycle completed successfully.
        summary:  Short human-readable description (logged to Timeline).
        metrics:  Arbitrary dict appended to loop.jsonl.
        fatal:    If True, the loop exits immediately (unrecoverable error).
    """
    ok: bool
    summary: str
    metrics: dict = field(default_factory=dict)
    fatal: bool = False


# ── File helpers ─────────────────────────────────────────────────────────────

def _metrics_dir(domain: str) -> Path:
    d = _domains_root() / domain / "metrics"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _state_path(domain: str) -> Path:
    return _metrics_dir(domain) / "loop_state.json"


def _jsonl_path(domain: str) -> Path:
    return _metrics_dir(domain) / "loop.jsonl"


def _readme_path(domain: str) -> Path:
    return _domains_root() / domain / "README.md"


def _load_state(domain: str) -> LoopState:
    p = _state_path(domain)
    if p.exists():
        try:
            raw = json.loads(p.read_text())
            state = LoopState.from_dict(raw)
            state.domain = domain  # always authoritative
            return state
        except Exception as exc:
            logger.warning("loop: could not load state from %s: %s — starting fresh", p, exc)
    return LoopState(domain=domain)


def _save_state(state: LoopState) -> None:
    p = _state_path(state.domain)
    try:
        p.write_text(json.dumps(state.to_dict(), default=str, indent=2))
    except OSError as exc:
        logger.error("loop: failed to save state to %s: %s", p, exc)


def _append_jsonl(domain: str, record: dict) -> None:
    p = _jsonl_path(domain)
    try:
        with open(p, "a") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
    except OSError as exc:
        logger.error("loop: failed to append to %s: %s", p, exc)


def _append_timeline(domain: str, line: str) -> None:
    readme = _readme_path(domain)
    if not readme.exists():
        logger.debug("loop: README not found at %s — skipping timeline", readme)
        return
    try:
        content = readme.read_text()
        marker = "## Timeline"
        if marker in content:
            idx = content.index(marker) + len(marker)
            content = content[:idx] + f"\n- {line}" + content[idx:]
        else:
            content += f"\n\n{marker}\n- {line}\n"
        readme.write_text(content)
    except OSError as exc:
        logger.error("loop: failed to update timeline at %s: %s", readme, exc)


# ── Core runner ──────────────────────────────────────────────────────────────

def run_once(
    cycle: Callable[[LoopState], CycleResult],
    cfg: LoopConfig,
    *,
    _clock: Optional[Callable[[], float]] = None,
    _sleep: Optional[Callable[[float], None]] = None,
) -> CycleResult:
    """
    Run exactly one cycle.

    Used by cron schedulers, tests, and single-shot invocations.
    Loads state, runs cycle, persists updated state, appends to loop.jsonl.

    Args:
        cycle:  Callable(LoopState) → CycleResult.
        cfg:    LoopConfig.
        _clock: Inject time.time (for tests).
        _sleep: Inject time.sleep (for tests) — not used here, present for API parity.
    """
    _clock = _clock or time.time
    state = _load_state(cfg.domain)

    ts = datetime.now(timezone.utc).isoformat()
    logger.info("loop[%s]: starting run #%d", cfg.domain, state.runs_completed + 1)

    try:
        result = cycle(state)
    except Exception as exc:
        logger.exception("loop[%s]: cycle raised: %s", cfg.domain, exc)
        result = CycleResult(ok=False, summary=f"exception: {exc}", fatal=False)

    # Update state
    state.last_run_ts = ts
    state.last_run_ok = result.ok
    state.last_summary = result.summary
    if result.ok:
        state.runs_completed += 1
    else:
        state.runs_failed += 1

    _save_state(state)

    # Append to loop.jsonl
    record = {
        "domain": cfg.domain,
        "run": state.runs_completed + state.runs_failed,
        "timestamp": ts,
        "ok": result.ok,
        "summary": result.summary,
        "fatal": result.fatal,
        **result.metrics,
    }
    _append_jsonl(cfg.domain, record)

    # Timeline
    ts_short = ts[:19].replace("T", " ")
    status = "OK" if result.ok else "FAIL"
    _append_timeline(
        cfg.domain,
        f"{ts_short} UTC | loop | run #{state.runs_completed + state.runs_failed} [{status}] {result.summary}",
    )

    logger.info(
        "loop[%s]: run #%d %s — %s",
        cfg.domain,
        state.runs_completed + state.runs_failed,
        status,
        result.summary,
    )
    return result


def run_loop(
    cycle: Callable[[LoopState], CycleResult],
    cfg: LoopConfig,
    *,
    _clock: Optional[Callable[[], float]] = None,
    _sleep: Optional[Callable[[float], None]] = None,
) -> None:
    """
    Run cycle repeatedly on cfg.interval_s schedule.

    Exits when:
    - cfg.max_runs reached
    - cycle returns fatal=True
    - cfg.drawdown_guard() returns True
    - SIGINT or SIGTERM received (graceful exit at sleep boundary)

    Args:
        cycle:  Callable(LoopState) → CycleResult. Must be idempotent.
        cfg:    LoopConfig.
        _clock: Inject time.time (for deterministic tests).
        _sleep: Inject time.sleep (for deterministic tests).
    """
    clock = _clock or time.time
    sleep = _sleep or time.sleep

    # ── SIGINT / SIGTERM handler ──────────────────────────────────────────
    _stop = {"requested": False}

    def _handle_signal(sig: int, frame: Any) -> None:
        logger.info("loop[%s]: received signal %d — stopping after current cycle", cfg.domain, sig)
        _stop["requested"] = True

    old_sigint = signal.signal(signal.SIGINT, _handle_signal)
    old_sigterm = signal.signal(signal.SIGTERM, _handle_signal)

    try:
        state = _load_state(cfg.domain)
        logger.info(
            "loop[%s]: starting (interval=%ss, max_runs=%s, resuming from run #%d)",
            cfg.domain, cfg.interval_s, cfg.max_runs,
            state.runs_completed + state.runs_failed,
        )

        while True:
            # ── Stop conditions (checked at top of each iteration) ────────
            if _stop["requested"]:
                logger.info("loop[%s]: stop requested — exiting cleanly", cfg.domain)
                break

            total_runs = state.runs_completed + state.runs_failed
            if cfg.max_runs is not None and state.runs_completed >= cfg.max_runs:
                logger.info(
                    "loop[%s]: reached max_runs=%d — exiting", cfg.domain, cfg.max_runs
                )
                break

            if cfg.drawdown_guard and cfg.drawdown_guard():
                logger.warning(
                    "loop[%s]: drawdown_guard triggered — emergency stop", cfg.domain
                )
                _append_timeline(cfg.domain, f"{datetime.now(timezone.utc).isoformat()[:19]} UTC | loop | DRAWDOWN KILL-SWITCH TRIGGERED")
                break

            # ── Run one cycle ──────────────────────────────────────────────
            t_start = clock()
            result = run_once(cycle, cfg, _clock=_clock, _sleep=_sleep)
            # Reload state (run_once saved it)
            state = _load_state(cfg.domain)

            if result.fatal:
                logger.error("loop[%s]: cycle returned fatal=True — stopping", cfg.domain)
                break

            if _stop["requested"]:
                break

            # ── Sleep until next cycle ─────────────────────────────────────
            elapsed = clock() - t_start
            base_wait = max(0.0, cfg.interval_s - elapsed)
            if cfg.jitter_s > 0:
                jitter = random.uniform(-cfg.jitter_s, cfg.jitter_s)
                wait = max(0.0, base_wait + jitter)
            else:
                wait = base_wait

            logger.debug(
                "loop[%s]: sleeping %.1fs (elapsed=%.1fs, jitter=%.1fs)",
                cfg.domain, wait, elapsed, cfg.jitter_s,
            )
            sleep(wait)

    finally:
        # Restore original signal handlers
        signal.signal(signal.SIGINT, old_sigint)
        signal.signal(signal.SIGTERM, old_sigterm)
        logger.info("loop[%s]: loop exited", cfg.domain)
