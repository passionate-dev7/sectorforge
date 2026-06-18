"""
Tests for sectorforge.collect

All deterministic — no network calls.
"""
from __future__ import annotations

import json
import pytest
from pathlib import Path


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_fake_categories(n: int = 5) -> list[dict]:
    return [
        {
            "id": str(i),
            "name": f"Sector{i}",
            "num_tokens": 10 + i,
            "market_cap": 1e9,
            "volume": 5e7,
            "market_cap_change": float(i),
            "volume_change": 1.0,
            "avg_price_change": float(i) / 2.0,
        }
        for i in range(n)
    ]


def _write_history(path: Path, dates: list[str], cats_per_day: list[list[dict]]) -> None:
    """Write multiple snapshot records to a JSONL file."""
    for d, cats in zip(dates, cats_per_day):
        record = {
            "date": d,
            "fetched_at": f"{d}T10:00:00+00:00",
            "categories": cats,
        }
        with open(path, "a") as f:
            f.write(json.dumps(record) + "\n")


# ── append_snapshot tests ─────────────────────────────────────────────────────

class TestAppendSnapshot:
    def test_creates_file(self, tmp_path: Path):
        from sectorforge.collect import append_snapshot
        cats = _make_fake_categories(3)
        path = tmp_path / "snapshots.jsonl"
        result = append_snapshot(cats, history_file=path)
        assert result is True
        assert path.exists()

    def test_file_contains_valid_json(self, tmp_path: Path):
        from sectorforge.collect import append_snapshot
        cats = _make_fake_categories(3)
        path = tmp_path / "snapshots.jsonl"
        append_snapshot(cats, history_file=path)
        lines = path.read_text().strip().split("\n")
        assert len(lines) == 1
        record = json.loads(lines[0])
        assert "date" in record
        assert "fetched_at" in record
        assert "categories" in record
        assert len(record["categories"]) == 3

    def test_idempotent_same_date(self, tmp_path: Path):
        from sectorforge.collect import append_snapshot
        cats = _make_fake_categories(3)
        path = tmp_path / "snapshots.jsonl"
        r1 = append_snapshot(cats, history_file=path, today="2026-06-20")
        r2 = append_snapshot(cats, history_file=path, today="2026-06-20")
        assert r1 is True
        assert r2 is False  # second call returns False (already exists)
        lines = [l for l in path.read_text().strip().split("\n") if l]
        assert len(lines) == 1  # only one entry per date

    def test_different_dates_both_appended(self, tmp_path: Path):
        from sectorforge.collect import append_snapshot
        cats = _make_fake_categories(3)
        path = tmp_path / "snapshots.jsonl"
        append_snapshot(cats, history_file=path, today="2026-06-19")
        append_snapshot(cats, history_file=path, today="2026-06-20")
        lines = [l for l in path.read_text().strip().split("\n") if l]
        assert len(lines) == 2

    def test_date_field_correct(self, tmp_path: Path):
        from sectorforge.collect import append_snapshot
        cats = _make_fake_categories(2)
        path = tmp_path / "snapshots.jsonl"
        append_snapshot(cats, history_file=path, today="2026-06-15")
        record = json.loads(path.read_text().strip())
        assert record["date"] == "2026-06-15"

    def test_categories_preserved(self, tmp_path: Path):
        from sectorforge.collect import append_snapshot
        cats = _make_fake_categories(5)
        path = tmp_path / "snapshots.jsonl"
        append_snapshot(cats, history_file=path)
        record = json.loads(path.read_text().strip())
        assert len(record["categories"]) == 5
        assert record["categories"][0]["name"] == "Sector0"


# ── load_history tests ────────────────────────────────────────────────────────

class TestLoadHistory:
    def test_empty_file_returns_empty(self, tmp_path: Path):
        from sectorforge.collect import load_history
        path = tmp_path / "snapshots.jsonl"
        path.touch()
        result = load_history(history_file=path)
        assert result == []

    def test_nonexistent_file_returns_empty(self, tmp_path: Path):
        from sectorforge.collect import load_history
        path = tmp_path / "no_such_file.jsonl"
        result = load_history(history_file=path)
        assert result == []

    def test_loads_records(self, tmp_path: Path):
        from sectorforge.collect import load_history
        path = tmp_path / "snapshots.jsonl"
        cats = _make_fake_categories(3)
        _write_history(path, ["2026-06-18", "2026-06-19", "2026-06-20"], [cats, cats, cats])
        records = load_history(history_file=path)
        assert len(records) == 3

    def test_window_respected(self, tmp_path: Path):
        from sectorforge.collect import load_history
        path = tmp_path / "snapshots.jsonl"
        dates = [f"2026-0{i+1}-01" for i in range(6)]
        cats = _make_fake_categories(2)
        _write_history(path, dates, [cats] * 6)
        records = load_history(history_file=path, window_days=3)
        assert len(records) == 3

    def test_sorted_ascending(self, tmp_path: Path):
        from sectorforge.collect import load_history
        path = tmp_path / "snapshots.jsonl"
        cats = _make_fake_categories(2)
        _write_history(path, ["2026-06-20", "2026-06-18", "2026-06-19"], [cats, cats, cats])
        records = load_history(history_file=path)
        dates = [r["date"] for r in records]
        assert dates == sorted(dates)


# ── compute_rolling_zscores tests ─────────────────────────────────────────────

class TestComputeRollingZscores:
    def test_insufficient_history_returns_empty(self, tmp_path: Path):
        from sectorforge.collect import compute_rolling_zscores
        path = tmp_path / "snapshots.jsonl"
        cats = _make_fake_categories(3)
        # Only 1 day
        _write_history(path, ["2026-06-20"], [cats])
        result = compute_rolling_zscores(history_file=path, window_days=14)
        assert result == {}

    def test_no_history_returns_empty(self, tmp_path: Path):
        from sectorforge.collect import compute_rolling_zscores
        path = tmp_path / "no_such.jsonl"
        result = compute_rolling_zscores(history_file=path)
        assert result == {}

    def test_returns_dict_with_categories(self, tmp_path: Path):
        from sectorforge.collect import compute_rolling_zscores
        path = tmp_path / "snapshots.jsonl"
        cats = _make_fake_categories(3)
        dates = ["2026-06-18", "2026-06-19", "2026-06-20"]
        # Vary market_cap_change across days
        day_cats = [
            [dict(c, market_cap_change=float(i + j)) for j, c in enumerate(cats)]
            for i in range(3)
        ]
        _write_history(path, dates, day_cats)
        result = compute_rolling_zscores(history_file=path, window_days=14)
        assert isinstance(result, dict)
        assert len(result) == 3

    def test_fields_present(self, tmp_path: Path):
        from sectorforge.collect import compute_rolling_zscores
        path = tmp_path / "snapshots.jsonl"
        cats = _make_fake_categories(3)
        dates = ["2026-06-18", "2026-06-19", "2026-06-20"]
        day_cats = [
            [dict(c, market_cap_change=float(i + j)) for j, c in enumerate(cats)]
            for i in range(3)
        ]
        _write_history(path, dates, day_cats)
        result = compute_rolling_zscores(history_file=path)
        for name, vals in result.items():
            assert "roc_z_rolling" in vals
            assert "breadth_z_rolling" in vals
            assert "n_days" in vals

    def test_values_are_floats(self, tmp_path: Path):
        from sectorforge.collect import compute_rolling_zscores
        path = tmp_path / "snapshots.jsonl"
        cats = _make_fake_categories(3)
        dates = ["2026-06-18", "2026-06-19", "2026-06-20"]
        day_cats = [
            [dict(c, market_cap_change=float(i * 2 + j)) for j, c in enumerate(cats)]
            for i in range(3)
        ]
        _write_history(path, dates, day_cats)
        result = compute_rolling_zscores(history_file=path)
        for vals in result.values():
            assert isinstance(vals["roc_z_rolling"], float)
            assert isinstance(vals["breadth_z_rolling"], float)
            assert isinstance(vals["n_days"], int)

    def test_n_days_correct(self, tmp_path: Path):
        from sectorforge.collect import compute_rolling_zscores
        path = tmp_path / "snapshots.jsonl"
        cats = _make_fake_categories(2)
        dates = ["2026-06-18", "2026-06-19", "2026-06-20"]
        day_cats = [
            [dict(c, market_cap_change=float(i)) for c in cats] for i in range(3)
        ]
        _write_history(path, dates, day_cats)
        result = compute_rolling_zscores(history_file=path)
        for vals in result.values():
            assert vals["n_days"] == 3

    def test_consistent_sector_names(self, tmp_path: Path):
        """Rolling z-scores should be keyed by category name."""
        from sectorforge.collect import compute_rolling_zscores
        path = tmp_path / "snapshots.jsonl"
        cats = [{"id": "1", "name": "DeFi", "num_tokens": 10, "market_cap": 1e9,
                 "volume": 5e7, "market_cap_change": 5.0, "volume_change": 1.0, "avg_price_change": 2.0},
                {"id": "2", "name": "GameFi", "num_tokens": 8, "market_cap": 5e8,
                 "volume": 2e7, "market_cap_change": -2.0, "volume_change": 0.5, "avg_price_change": -1.0}]
        _write_history(path, ["2026-06-19", "2026-06-20"], [cats, cats])
        result = compute_rolling_zscores(history_file=path)
        assert "DeFi" in result or "GameFi" in result
