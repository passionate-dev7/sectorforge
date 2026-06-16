"""
Tests for shared/loop.py — deterministic, no real I/O except tmp_path.

Uses injected clock/sleep callables to make scheduling deterministic.
All file paths are redirected to tmp_path via monkeypatching.
"""
from __future__ import annotations

import json
import time as _real_time
from pathlib import Path
from typing import Optional

import pytest

import shared.loop as loop_module
from shared.loop import (
    CycleResult,
    LoopConfig,
    LoopState,
    _load_state,
    _save_state,
    _state_path,
    _jsonl_path,
    run_loop,
    run_once,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def tmp_domains(tmp_path, monkeypatch):
    """Redirect _domains_root() to a fresh tmp dir for each test."""
    domains_root = tmp_path / "domains"
    domains_root.mkdir()
    monkeypatch.setattr(loop_module, "_domains_root", lambda: domains_root)
    return domains_root


def make_domain(tmp_domains: Path, domain: str) -> Path:
    """Create a domain directory with README.md so timeline writes work."""
    d = tmp_domains / domain
    d.mkdir(parents=True, exist_ok=True)
    readme = d / "README.md"
    readme.write_text(f"# {domain}\n\n## Timeline\n")
    return d


# ── Clock / sleep helpers ─────────────────────────────────────────────────────

class FakeClock:
    """Monotonically increasing fake clock."""

    def __init__(self, start: float = 1_000_000.0):
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class RecordingSleep:
    """Records sleep durations without blocking."""

    def __init__(self):
        self.calls: list[float] = []

    def __call__(self, duration: float) -> None:
        self.calls.append(duration)


# ── LoopConfig tests ─────────────────────────────────────────────────────────

def test_loop_config_defaults():
    cfg = LoopConfig(domain="aegis", interval_s=60)
    assert cfg.max_runs is None
    assert cfg.jitter_s == 0.0
    assert cfg.drawdown_guard is None


def test_loop_config_all_fields():
    guard = lambda: False
    cfg = LoopConfig(
        domain="polymath",
        interval_s=300,
        max_runs=10,
        jitter_s=5.0,
        drawdown_guard=guard,
    )
    assert cfg.domain == "polymath"
    assert cfg.max_runs == 10
    assert cfg.jitter_s == 5.0
    assert cfg.drawdown_guard is guard


# ── CycleResult tests ─────────────────────────────────────────────────────────

def test_cycle_result_ok():
    r = CycleResult(ok=True, summary="all good", metrics={"nav": 100.0})
    assert r.ok is True
    assert r.fatal is False


def test_cycle_result_fatal():
    r = CycleResult(ok=False, summary="oops", fatal=True)
    assert r.fatal is True


# ── LoopState persistence ──────────────────────────────────────────────────────

def test_state_roundtrip(tmp_domains):
    make_domain(tmp_domains, "aegis")
    state = LoopState(
        domain="aegis",
        runs_completed=5,
        runs_failed=2,
        last_run_ts="2026-06-21T12:00:00+00:00",
        last_run_ok=True,
        last_summary="swap done",
        extra={"foo": "bar"},
    )
    _save_state(state)
    loaded = _load_state("aegis")
    assert loaded.runs_completed == 5
    assert loaded.runs_failed == 2
    assert loaded.last_run_ts == "2026-06-21T12:00:00+00:00"
    assert loaded.last_summary == "swap done"
    assert loaded.extra == {"foo": "bar"}


def test_load_state_missing_returns_fresh(tmp_domains):
    make_domain(tmp_domains, "aegis")
    state = _load_state("aegis")
    assert state.runs_completed == 0
    assert state.runs_failed == 0


def test_load_state_corrupt_returns_fresh(tmp_domains):
    make_domain(tmp_domains, "aegis")
    # Write corrupted JSON
    _state_path("aegis").parent.mkdir(parents=True, exist_ok=True)
    _state_path("aegis").write_text("NOT JSON {{")
    state = _load_state("aegis")
    assert state.runs_completed == 0


# ── run_once tests ────────────────────────────────────────────────────────────

def test_run_once_ok(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()

    def cycle(state: LoopState) -> CycleResult:
        return CycleResult(ok=True, summary="test ok", metrics={"nav": 42.0})

    cfg = LoopConfig(domain="aegis", interval_s=60)
    result = run_once(cycle, cfg, _clock=clock)

    assert result.ok is True
    assert result.summary == "test ok"


def test_run_once_updates_state(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()

    def cycle(state: LoopState) -> CycleResult:
        return CycleResult(ok=True, summary="done")

    cfg = LoopConfig(domain="aegis", interval_s=60)
    run_once(cycle, cfg, _clock=clock)

    state = _load_state("aegis")
    assert state.runs_completed == 1
    assert state.runs_failed == 0
    assert state.last_run_ok is True
    assert state.last_summary == "done"


def test_run_once_failed_cycle_increments_failed(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()

    def cycle(state: LoopState) -> CycleResult:
        return CycleResult(ok=False, summary="error")

    cfg = LoopConfig(domain="aegis", interval_s=60)
    run_once(cycle, cfg, _clock=clock)

    state = _load_state("aegis")
    assert state.runs_completed == 0
    assert state.runs_failed == 1


def test_run_once_exception_is_caught(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()

    def cycle(state: LoopState) -> CycleResult:
        raise ValueError("boom")

    cfg = LoopConfig(domain="aegis", interval_s=60)
    result = run_once(cycle, cfg, _clock=clock)

    assert result.ok is False
    assert "boom" in result.summary


def test_run_once_appends_jsonl(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()

    def cycle(state: LoopState) -> CycleResult:
        return CycleResult(ok=True, summary="cycle", metrics={"score": 99})

    cfg = LoopConfig(domain="aegis", interval_s=60)
    run_once(cycle, cfg, _clock=clock)

    p = _jsonl_path("aegis")
    assert p.exists()
    lines = p.read_text().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["ok"] is True
    assert record["domain"] == "aegis"
    assert record["score"] == 99


def test_run_once_multiple_calls_accumulate(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()

    counter = {"n": 0}

    def cycle(state: LoopState) -> CycleResult:
        counter["n"] += 1
        return CycleResult(ok=True, summary=f"run {counter['n']}")

    cfg = LoopConfig(domain="aegis", interval_s=60)
    run_once(cycle, cfg, _clock=clock)
    run_once(cycle, cfg, _clock=clock)
    run_once(cycle, cfg, _clock=clock)

    state = _load_state("aegis")
    assert state.runs_completed == 3

    p = _jsonl_path("aegis")
    assert len(p.read_text().splitlines()) == 3


def test_run_once_appends_timeline(tmp_domains):
    domain_dir = make_domain(tmp_domains, "aegis")
    clock = FakeClock()

    def cycle(state: LoopState) -> CycleResult:
        return CycleResult(ok=True, summary="timeline test")

    cfg = LoopConfig(domain="aegis", interval_s=60)
    run_once(cycle, cfg, _clock=clock)

    readme = domain_dir / "README.md"
    content = readme.read_text()
    assert "timeline test" in content
    assert "OK" in content


def test_run_once_resumes_from_state(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()

    # Pre-seed state with 7 completed runs
    seed_state = LoopState(domain="aegis", runs_completed=7, runs_failed=1)
    _save_state(seed_state)

    seen_runs: list[int] = []

    def cycle(state: LoopState) -> CycleResult:
        seen_runs.append(state.runs_completed)
        return CycleResult(ok=True, summary="resumed")

    cfg = LoopConfig(domain="aegis", interval_s=60)
    run_once(cycle, cfg, _clock=clock)

    # Cycle should see the pre-existing 7 runs in state
    assert seen_runs[0] == 7
    final = _load_state("aegis")
    assert final.runs_completed == 8


# ── run_loop tests ────────────────────────────────────────────────────────────

def test_run_loop_max_runs(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()
    sleep_rec = RecordingSleep()
    run_count = {"n": 0}

    def cycle(state: LoopState) -> CycleResult:
        run_count["n"] += 1
        clock.advance(0.1)  # simulate fast cycle
        return CycleResult(ok=True, summary=f"run {run_count['n']}")

    cfg = LoopConfig(domain="aegis", interval_s=1.0, max_runs=3)
    run_loop(cycle, cfg, _clock=clock, _sleep=sleep_rec)

    assert run_count["n"] == 3
    state = _load_state("aegis")
    assert state.runs_completed == 3


def test_run_loop_fatal_stops_early(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()
    sleep_rec = RecordingSleep()
    run_count = {"n": 0}

    def cycle(state: LoopState) -> CycleResult:
        run_count["n"] += 1
        if run_count["n"] == 2:
            return CycleResult(ok=False, summary="fatal error", fatal=True)
        return CycleResult(ok=True, summary="ok")

    cfg = LoopConfig(domain="aegis", interval_s=1.0, max_runs=10)
    run_loop(cycle, cfg, _clock=clock, _sleep=sleep_rec)

    # Should have stopped at run 2 (fatal=True)
    assert run_count["n"] == 2


def test_run_loop_drawdown_guard_stops(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()
    sleep_rec = RecordingSleep()
    run_count = {"n": 0}

    trigger_at = {"n": 3}

    def guard() -> bool:
        return run_count["n"] >= trigger_at["n"]

    def cycle(state: LoopState) -> CycleResult:
        run_count["n"] += 1
        clock.advance(0.1)
        return CycleResult(ok=True, summary="ok")

    cfg = LoopConfig(
        domain="aegis", interval_s=1.0, max_runs=100, drawdown_guard=guard
    )
    run_loop(cycle, cfg, _clock=clock, _sleep=sleep_rec)

    # Guard triggers when run_count >= 3, so cycle runs 3 times then guard fires
    assert run_count["n"] == 3


def test_run_loop_sleep_respects_interval(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()
    sleep_rec = RecordingSleep()
    run_count = {"n": 0}

    def cycle(state: LoopState) -> CycleResult:
        run_count["n"] += 1
        clock.advance(0.5)  # cycle takes 0.5s
        return CycleResult(ok=True, summary="ok")

    cfg = LoopConfig(domain="aegis", interval_s=5.0, max_runs=2)
    run_loop(cycle, cfg, _clock=clock, _sleep=sleep_rec)

    # Each sleep should be ~4.5s (interval - elapsed)
    assert len(sleep_rec.calls) == 2
    for s in sleep_rec.calls:
        assert abs(s - 4.5) < 0.1, f"Expected ~4.5s sleep, got {s}"


def test_run_loop_jitter_applied(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()
    sleep_rec = RecordingSleep()

    def cycle(state: LoopState) -> CycleResult:
        clock.advance(0.0)
        return CycleResult(ok=True, summary="ok")

    import random
    random.seed(42)

    cfg = LoopConfig(domain="aegis", interval_s=10.0, max_runs=5, jitter_s=3.0)
    run_loop(cycle, cfg, _clock=clock, _sleep=sleep_rec)

    # With jitter, sleep values should vary (not all identical)
    assert len(sleep_rec.calls) == 5
    # At least some variation expected
    assert len(set(round(s, 3) for s in sleep_rec.calls)) > 1


def test_run_loop_state_persisted_across_iterations(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()
    sleep_rec = RecordingSleep()

    def cycle(state: LoopState) -> CycleResult:
        clock.advance(0.1)
        return CycleResult(ok=True, summary="loop state test")

    cfg = LoopConfig(domain="aegis", interval_s=1.0, max_runs=4)
    run_loop(cycle, cfg, _clock=clock, _sleep=sleep_rec)

    state = _load_state("aegis")
    assert state.runs_completed == 4


def test_run_loop_jsonl_has_correct_count(tmp_domains):
    make_domain(tmp_domains, "aegis")
    clock = FakeClock()
    sleep_rec = RecordingSleep()

    def cycle(state: LoopState) -> CycleResult:
        clock.advance(0.1)
        return CycleResult(ok=True, summary="x", metrics={"val": 1})

    cfg = LoopConfig(domain="aegis", interval_s=1.0, max_runs=5)
    run_loop(cycle, cfg, _clock=clock, _sleep=sleep_rec)

    p = _jsonl_path("aegis")
    lines = p.read_text().splitlines()
    assert len(lines) == 5
    for line in lines:
        record = json.loads(line)
        assert record["domain"] == "aegis"
        assert record["ok"] is True
