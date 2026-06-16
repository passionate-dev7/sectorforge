"""Tests for shared/logbook.py — uses a temp directory, no side effects."""
import json
import tempfile
from pathlib import Path

import pytest

# Patch the _domains_root to use a temp directory in all tests
import shared.logbook as logbook_module


@pytest.fixture
def tmp_domains(tmp_path, monkeypatch):
    """Create a temporary domains/aegis/metrics structure."""
    domains_root = tmp_path / "domains"
    domains_root.mkdir()
    # Patch _domains_root so logbook writes here
    monkeypatch.setattr(logbook_module, "_domains_root", lambda: domains_root)
    return domains_root


def test_log_decision_creates_file(tmp_domains):
    logbook_module.log_decision("aegis", {
        "type": "signal",
        "agent": "aegis",
        "action": "buy BNB",
        "summary": "Fear & Greed=72 → risk-on",
    })
    path = tmp_domains / "aegis" / "metrics" / "decisions.jsonl"
    assert path.exists()


def test_log_decision_valid_jsonl(tmp_domains):
    logbook_module.log_decision("aegis", {
        "type": "trade",
        "agent": "aegis",
        "sell": "USDT",
        "buy": "BNB",
        "amount_usd": 100.0,
    })
    path = tmp_domains / "aegis" / "metrics" / "decisions.jsonl"
    lines = path.read_text().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["type"] == "trade"
    assert "timestamp" in record


def test_log_decision_appends(tmp_domains):
    for i in range(3):
        logbook_module.log_decision("aegis", {"type": "signal", "n": i})
    path = tmp_domains / "aegis" / "metrics" / "decisions.jsonl"
    lines = path.read_text().splitlines()
    assert len(lines) == 3


def test_log_decision_adds_timestamp(tmp_domains):
    logbook_module.log_decision("aegis", {"type": "signal"})
    path = tmp_domains / "aegis" / "metrics" / "decisions.jsonl"
    record = json.loads(path.read_text().splitlines()[0])
    assert "timestamp" in record
    assert "T" in record["timestamp"]  # ISO8601


def test_read_decisions_empty(tmp_domains):
    result = logbook_module.read_decisions("newdomain", last_n=10)
    assert result == []


def test_read_decisions_returns_records(tmp_domains):
    for i in range(5):
        logbook_module.log_decision("polymath", {"type": "signal", "idx": i})
    records = logbook_module.read_decisions("polymath", last_n=3)
    assert len(records) == 3
    # Should be the last 3
    assert records[-1]["idx"] == 4


def test_log_decision_preserves_existing_timestamp(tmp_domains):
    ts = "2026-06-21T00:00:00+00:00"
    logbook_module.log_decision("aegis", {"type": "signal", "timestamp": ts})
    path = tmp_domains / "aegis" / "metrics" / "decisions.jsonl"
    record = json.loads(path.read_text().splitlines()[0])
    assert record["timestamp"] == ts


def test_different_domains_separate_files(tmp_domains):
    logbook_module.log_decision("aegis", {"type": "signal"})
    logbook_module.log_decision("polymath", {"type": "signal"})

    aegis_path = tmp_domains / "aegis" / "metrics" / "decisions.jsonl"
    poly_path = tmp_domains / "polymath" / "metrics" / "decisions.jsonl"
    assert aegis_path.exists()
    assert poly_path.exists()
    # Each domain only has its own records
    assert len(aegis_path.read_text().splitlines()) == 1
    assert len(poly_path.read_text().splitlines()) == 1
