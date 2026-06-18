"""
Tests for sectorforge.loop

All deterministic — pipeline and collect calls are mocked.
"""
from __future__ import annotations

import json
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock
from datetime import datetime


# ── Helpers ───────────────────────────────────────────────────────────────────

def _fake_spec(
    fg: int = 45,
    regime: str = "Neutral",
    sectors: list[str] | None = None,
    buy_syms: list[str] | None = None,
    avoid_syms: list[str] | None = None,
) -> dict:
    selected = sectors or ["DeFi"]
    buys = buy_syms or ["CAKE"]
    avoids = avoid_syms or []
    return {
        "regime": {"fear_greed_value": fg, "fear_greed_label": regime},
        "sector_scores": [
            {"name": s, "selected": True} for s in selected
        ] + [
            {"name": "OtherSector", "selected": False}
        ],
        "token_signals": (
            [{"symbol": s, "action": "BUY"} for s in buys]
            + [{"symbol": s, "action": "AVOID"} for s in avoids]
        ),
    }


# ── run_loop_cycle tests ──────────────────────────────────────────────────────

class TestRunLoopCycle:
    def test_returns_dict(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec()):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert isinstance(result, dict)

    def test_ok_true_on_success(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec()):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert result["ok"] is True

    def test_timestamp_present(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec()):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert "timestamp" in result
        dt = datetime.fromisoformat(result["timestamp"])
        assert dt is not None

    def test_fear_greed_extracted(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec(fg=37)):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert result["fear_greed"] == 37

    def test_regime_extracted(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec(regime="Fear")):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert result["regime"] == "Fear"

    def test_selected_sectors_extracted(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec(sectors=["DeFi", "GameFi"])):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert "DeFi" in result["top_sectors"]
        assert "GameFi" in result["top_sectors"]

    def test_unselected_sector_excluded(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec(sectors=["DeFi"])):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert "OtherSector" not in result["top_sectors"]

    def test_buy_signals_extracted(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec(buy_syms=["CAKE", "XVS"])):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert "CAKE" in result["buy_signals"]
        assert "XVS" in result["buy_signals"]

    def test_avoid_signals_excluded(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec(
                 buy_syms=["CAKE"], avoid_syms=["BNB"]
             )):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert "BNB" not in result["buy_signals"]

    def test_ok_false_on_pipeline_error(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", side_effect=Exception("CMC down")):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert result["ok"] is False
        assert result["error"] is not None
        assert "CMC down" in result["error"]

    def test_error_none_on_success(self):
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec()):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert result["error"] is None

    def test_collect_failure_doesnt_abort(self):
        """collect_once() failure should not abort the cycle (non-fatal)."""
        with patch("sectorforge.loop.collect_once", side_effect=Exception("write error")), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec()):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert result["ok"] is True

    def test_empty_sectors_and_signals(self):
        spec = {
            "regime": {"fear_greed_value": 50, "fear_greed_label": "Neutral"},
            "sector_scores": [],
            "token_signals": [],
        }
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=spec):
            from sectorforge.loop import run_loop_cycle
            result = run_loop_cycle()
        assert result["top_sectors"] == []
        assert result["buy_signals"] == []


# ── run_loop tests ────────────────────────────────────────────────────────────

class TestRunLoop:
    def test_single_run_creates_jsonl(self, tmp_path: Path):
        loop_file = tmp_path / "loop.jsonl"
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec()):
            from sectorforge.loop import run_loop
            run_loop(interval_s=0, max_runs=1, metrics_file=loop_file)
        assert loop_file.exists()

    def test_single_run_writes_one_line(self, tmp_path: Path):
        loop_file = tmp_path / "loop.jsonl"
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec()):
            from sectorforge.loop import run_loop
            run_loop(interval_s=0, max_runs=1, metrics_file=loop_file)
        lines = [l for l in loop_file.read_text().strip().split("\n") if l]
        assert len(lines) == 1

    def test_multiple_runs_append(self, tmp_path: Path):
        loop_file = tmp_path / "loop.jsonl"
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec()):
            from sectorforge.loop import run_loop
            run_loop(interval_s=0, max_runs=3, metrics_file=loop_file)
        lines = [l for l in loop_file.read_text().strip().split("\n") if l]
        assert len(lines) == 3

    def test_jsonl_line_is_valid_json(self, tmp_path: Path):
        loop_file = tmp_path / "loop.jsonl"
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec()):
            from sectorforge.loop import run_loop
            run_loop(interval_s=0, max_runs=1, metrics_file=loop_file)
        line = loop_file.read_text().strip()
        record = json.loads(line)
        assert "ok" in record
        assert "timestamp" in record

    def test_error_cycle_still_writes(self, tmp_path: Path):
        loop_file = tmp_path / "loop.jsonl"
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", side_effect=Exception("api down")):
            from sectorforge.loop import run_loop
            run_loop(interval_s=0, max_runs=1, metrics_file=loop_file)
        assert loop_file.exists()
        record = json.loads(loop_file.read_text().strip())
        assert record["ok"] is False

    def test_creates_parent_dir(self, tmp_path: Path):
        deep_file = tmp_path / "nested" / "deep" / "loop.jsonl"
        with patch("sectorforge.loop.collect_once", return_value=None), \
             patch("sectorforge.loop.run_sectorforge_pipeline", return_value=_fake_spec()):
            from sectorforge.loop import run_loop
            run_loop(interval_s=0, max_runs=1, metrics_file=deep_file)
        assert deep_file.exists()
