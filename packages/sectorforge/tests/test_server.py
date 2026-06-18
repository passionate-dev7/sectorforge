"""
Tests for sectorforge.server (FastAPI rotation API).

Uses TestClient — no real network calls; CMC functions are mocked.
"""
from __future__ import annotations

import json
import os
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    """TestClient with REPORTS_DIR patched to tmp_path and CMC_API_KEY set."""
    monkeypatch.setenv("CMC_API_KEY", "test_api_key_for_tests")
    import sectorforge.server as srv
    monkeypatch.setattr(srv, "REPORTS_DIR", tmp_path)
    from fastapi.testclient import TestClient
    return TestClient(srv.app)


@pytest.fixture
def client_with_spec(tmp_path: Path, monkeypatch):
    """TestClient with a pre-written strategy_spec.json in REPORTS_DIR."""
    monkeypatch.setenv("CMC_API_KEY", "test_api_key_for_tests")
    import sectorforge.server as srv
    monkeypatch.setattr(srv, "REPORTS_DIR", tmp_path)
    spec_file = tmp_path / "strategy_spec.json"
    spec_file.write_text(json.dumps({"$schema": "sectorforge-strategy-spec-v1", "test_key": "val"}))
    from fastapi.testclient import TestClient
    return TestClient(srv.app), tmp_path


# ── /health tests ─────────────────────────────────────────────────────────────

class TestHealthRoute:
    def test_returns_200(self, client):
        r = client.get("/health")
        assert r.status_code == 200

    def test_status_ok(self, client):
        r = client.get("/health")
        assert r.json()["status"] == "ok"

    def test_version_present(self, client):
        r = client.get("/health")
        assert "version" in r.json()

    def test_version_value(self, client):
        r = client.get("/health")
        assert r.json()["version"] == "1.0.0"

    def test_timestamp_present(self, client):
        r = client.get("/health")
        assert "timestamp" in r.json()

    def test_timestamp_is_iso(self, client):
        from datetime import datetime
        r = client.get("/health")
        ts = r.json()["timestamp"]
        dt = datetime.fromisoformat(ts)
        assert dt is not None


# ── /spec tests ───────────────────────────────────────────────────────────────

class TestSpecRoute:
    def test_404_when_no_spec(self, client):
        r = client.get("/spec")
        assert r.status_code == 404

    def test_404_body_has_error(self, client):
        r = client.get("/spec")
        assert "error" in r.json()
        assert r.json()["error"] == "no_spec_yet"

    def test_404_has_hint(self, client):
        r = client.get("/spec")
        assert "hint" in r.json()

    def test_returns_200_with_spec_file(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        import sectorforge.server as srv
        monkeypatch.setattr(srv, "REPORTS_DIR", tmp_path)
        spec_file = tmp_path / "strategy_spec.json"
        spec_file.write_text(json.dumps({"$schema": "sectorforge-v1", "x": 42}))
        from fastapi.testclient import TestClient
        tc = TestClient(srv.app)
        r = tc.get("/spec")
        assert r.status_code == 200

    def test_returns_spec_content(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        import sectorforge.server as srv
        monkeypatch.setattr(srv, "REPORTS_DIR", tmp_path)
        spec_file = tmp_path / "strategy_spec.json"
        spec_file.write_text(json.dumps({"magic": "value_123"}))
        from fastapi.testclient import TestClient
        tc = TestClient(srv.app)
        r = tc.get("/spec")
        assert r.json()["magic"] == "value_123"


# ── /rotation tests ───────────────────────────────────────────────────────────

class TestRotationRoute:
    def _fake_cats(self):
        return [
            {
                "id": "s1", "name": "DeFi", "num_tokens": 20,
                "market_cap": 2e9, "volume": 5e7,
                "market_cap_change": 8.0, "volume_change": 2.0,
                "avg_price_change": 3.0,
            }
        ]

    def test_returns_200(self, client, monkeypatch):
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        with patch("sectorforge.server.get_categories", return_value=self._fake_cats()), \
             patch("sectorforge.server.get_fear_greed", return_value=45), \
             patch("sectorforge.server.load_universe", return_value={"CAKE": "0xabc"}), \
             patch("sectorforge.server.get_category_tokens", return_value=[]):
            r = client.get("/rotation")
        assert r.status_code == 200

    def test_fear_greed_in_response(self, client, monkeypatch):
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        with patch("sectorforge.server.get_categories", return_value=self._fake_cats()), \
             patch("sectorforge.server.get_fear_greed", return_value=55), \
             patch("sectorforge.server.load_universe", return_value={}), \
             patch("sectorforge.server.get_category_tokens", return_value=[]):
            r = client.get("/rotation")
        assert r.json()["fear_greed"] == 55

    def test_required_fields_present(self, client, monkeypatch):
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        with patch("sectorforge.server.get_categories", return_value=self._fake_cats()), \
             patch("sectorforge.server.get_fear_greed", return_value=45), \
             patch("sectorforge.server.load_universe", return_value={}), \
             patch("sectorforge.server.get_category_tokens", return_value=[]):
            r = client.get("/rotation")
        data = r.json()
        assert "fear_greed" in data
        assert "regime" in data
        assert "top_sectors" in data
        assert "target_tokens" in data
        assert "generated_at" in data
        assert "ensemble_available" in data

    def test_top_sectors_is_list(self, client, monkeypatch):
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        with patch("sectorforge.server.get_categories", return_value=self._fake_cats()), \
             patch("sectorforge.server.get_fear_greed", return_value=45), \
             patch("sectorforge.server.load_universe", return_value={}), \
             patch("sectorforge.server.get_category_tokens", return_value=[]):
            r = client.get("/rotation")
        assert isinstance(r.json()["top_sectors"], list)

    def test_target_tokens_is_list(self, client, monkeypatch):
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        with patch("sectorforge.server.get_categories", return_value=self._fake_cats()), \
             patch("sectorforge.server.get_fear_greed", return_value=45), \
             patch("sectorforge.server.load_universe", return_value={}), \
             patch("sectorforge.server.get_category_tokens", return_value=[]):
            r = client.get("/rotation")
        assert isinstance(r.json()["target_tokens"], list)

    def test_regime_has_expected_fields(self, client, monkeypatch):
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        with patch("sectorforge.server.get_categories", return_value=self._fake_cats()), \
             patch("sectorforge.server.get_fear_greed", return_value=45), \
             patch("sectorforge.server.load_universe", return_value={}), \
             patch("sectorforge.server.get_category_tokens", return_value=[]):
            r = client.get("/rotation")
        regime = r.json()["regime"]
        assert "fear_greed_value" in regime
        assert "regime_mode" in regime

    def test_empty_categories_still_returns_ok(self, client, monkeypatch):
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        with patch("sectorforge.server.get_categories", return_value=[]), \
             patch("sectorforge.server.get_fear_greed", return_value=50), \
             patch("sectorforge.server.load_universe", return_value={}):
            r = client.get("/rotation")
        assert r.status_code == 200
        assert r.json()["top_sectors"] == []

    def test_generated_at_is_iso(self, client, monkeypatch):
        from datetime import datetime
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        with patch("sectorforge.server.get_categories", return_value=[]), \
             patch("sectorforge.server.get_fear_greed", return_value=50), \
             patch("sectorforge.server.load_universe", return_value={}):
            r = client.get("/rotation")
        ts = r.json()["generated_at"]
        dt = datetime.fromisoformat(ts)
        assert dt is not None

    def test_sector_score_fields(self, client, monkeypatch):
        monkeypatch.setenv("CMC_API_KEY", "testkey")
        with patch("sectorforge.server.get_categories", return_value=self._fake_cats()), \
             patch("sectorforge.server.get_fear_greed", return_value=45), \
             patch("sectorforge.server.load_universe", return_value={}), \
             patch("sectorforge.server.get_category_tokens", return_value=[]):
            r = client.get("/rotation")
        sectors = r.json()["top_sectors"]
        if sectors:
            s = sectors[0]
            assert "name" in s
            assert "score" in s
            assert "selected" in s
