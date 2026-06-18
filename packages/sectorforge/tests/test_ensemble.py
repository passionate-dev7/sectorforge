"""
Tests for sectorforge.ensemble

All deterministic — no network calls (httpx.post is mocked).
"""
from __future__ import annotations

import pytest
from unittest.mock import patch, MagicMock

from sectorforge.ensemble import (
    compute_ensemble_score,
    select_ensemble_sectors,
    fetch_narrative_scores,
)
from sectorforge.factors.sector_score import SectorScore


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_sector_score(
    name: str = "DeFi",
    cat_id: str = "s1",
    score: float = 1.5,
    roc_z: float = 1.2,
) -> SectorScore:
    return SectorScore(
        category_id=cat_id,
        name=name,
        roc_7d=8.0,
        roc_z=roc_z,
        breadth=0.6,
        breadth_z=0.5,
        sector_score=score,
        volume_24h=5e7,
        regime_gated=False,
        selected=True,
    )


# ── compute_ensemble_score tests ──────────────────────────────────────────────

class TestComputeEnsembleScore:
    def test_returns_list(self):
        sc = _make_sector_score()
        result = compute_ensemble_score([sc], {}, {})
        assert isinstance(result, list)
        assert len(result) == 1

    def test_fields_present(self):
        sc = _make_sector_score()
        result = compute_ensemble_score([sc], {}, {})
        r = result[0]
        assert "category_id" in r
        assert "name" in r
        assert "ensemble_score" in r
        assert "confidence" in r
        assert "base_score" in r
        assert "narrative_confirmed" in r
        assert "history_z_used" in r

    def test_category_id_preserved(self):
        sc = _make_sector_score(cat_id="custom_id_123")
        result = compute_ensemble_score([sc], {}, {})
        assert result[0]["category_id"] == "custom_id_123"

    def test_name_preserved(self):
        sc = _make_sector_score(name="GameFi")
        result = compute_ensemble_score([sc], {}, {})
        assert result[0]["name"] == "GameFi"

    def test_no_narrative_no_history(self):
        sc = _make_sector_score(score=1.0, roc_z=1.0)
        result = compute_ensemble_score([sc], {}, {})
        # ensemble = 0.5*1.0 + 0.3*1.0 + 0.2*0.0 = 0.8
        assert result[0]["ensemble_score"] == pytest.approx(0.8, abs=0.001)

    def test_narrative_confirmed_boosts_score(self):
        sc = _make_sector_score("DeFi", score=1.0, roc_z=1.0)
        no_narrative = compute_ensemble_score([sc], {}, {})
        with_narrative = compute_ensemble_score([sc], {"DeFi": 0.2}, {})
        assert with_narrative[0]["ensemble_score"] > no_narrative[0]["ensemble_score"]

    def test_narrative_confirmed_flag(self):
        sc = _make_sector_score("DeFi", score=1.0, roc_z=1.0)
        result_no = compute_ensemble_score([sc], {}, {})
        result_yes = compute_ensemble_score([sc], {"DeFi": 0.2}, {})
        assert result_no[0]["narrative_confirmed"] is False
        assert result_yes[0]["narrative_confirmed"] is True

    def test_history_z_used_when_available(self):
        sc = _make_sector_score("DeFi", score=1.0, roc_z=0.5)
        history = {"DeFi": {"roc_z_rolling": 2.0, "n_days": 5}}
        result = compute_ensemble_score([sc], {}, history)
        assert result[0]["history_z_used"] == pytest.approx(2.0)

    def test_fallback_to_roc_z_when_no_history(self):
        sc = _make_sector_score("DeFi", score=1.0, roc_z=1.5)
        result = compute_ensemble_score([sc], {}, {})
        assert result[0]["history_z_used"] == pytest.approx(1.5)

    def test_sorted_descending(self):
        sc1 = _make_sector_score("DeFi",   cat_id="s1", score=2.0, roc_z=1.5)
        sc2 = _make_sector_score("GameFi", cat_id="s2", score=0.5, roc_z=0.2)
        result = compute_ensemble_score([sc1, sc2], {}, {})
        assert result[0]["ensemble_score"] >= result[1]["ensemble_score"]

    def test_empty_input_returns_empty(self):
        result = compute_ensemble_score([], {}, {})
        assert result == []

    def test_high_confidence_with_narrative_and_history(self):
        sc = _make_sector_score("DeFi", score=1.5, roc_z=1.2)
        history = {"DeFi": {"roc_z_rolling": 1.8, "n_days": 10}}
        result = compute_ensemble_score([sc], {"DeFi": 0.2}, history)
        assert result[0]["confidence"] == "HIGH"

    def test_medium_confidence_positive_score_no_narrative(self):
        sc = _make_sector_score("DeFi", score=1.0, roc_z=1.0)
        result = compute_ensemble_score([sc], {}, {})
        assert result[0]["confidence"] in ("MEDIUM", "HIGH")

    def test_low_confidence_for_negative_score(self):
        sc = _make_sector_score("DeFi", score=-1.0, roc_z=-0.5)
        result = compute_ensemble_score([sc], {}, {})
        assert result[0]["confidence"] == "LOW"

    def test_ensemble_formula(self):
        """Verify: ensemble = 0.5*base + 0.3*history_z + 0.2*narrative_flag."""
        sc = _make_sector_score("DeFi", score=2.0, roc_z=0.0)
        history = {"DeFi": {"roc_z_rolling": 1.0, "n_days": 3}}
        # ensemble = 0.5*2.0 + 0.3*1.0 + 0.2*1.0 = 1.0 + 0.3 + 0.2 = 1.5
        result = compute_ensemble_score([sc], {"DeFi": 0.2}, history)
        assert result[0]["ensemble_score"] == pytest.approx(1.5, abs=0.001)

    def test_multiple_sectors(self):
        scs = [
            _make_sector_score("DeFi",   cat_id="s1", score=2.0),
            _make_sector_score("GameFi", cat_id="s2", score=1.0),
            _make_sector_score("Layer1", cat_id="s3", score=-0.5),
        ]
        result = compute_ensemble_score(scs, {}, {})
        assert len(result) == 3
        # Verify sorted descending
        for i in range(len(result) - 1):
            assert result[i]["ensemble_score"] >= result[i + 1]["ensemble_score"]


# ── select_ensemble_sectors tests ─────────────────────────────────────────────

class TestSelectEnsembleSectors:
    def test_selects_positive_scores(self):
        scores = [
            {"category_id": "s1", "name": "DeFi",   "ensemble_score": 1.5},
            {"category_id": "s2", "name": "GameFi", "ensemble_score": -0.5},
        ]
        selected = select_ensemble_sectors(scores, max_sectors=2)
        assert "s1" in selected
        assert "s2" not in selected

    def test_respects_max_sectors(self):
        scores = [
            {"category_id": f"s{i}", "name": f"Sector{i}", "ensemble_score": float(10 - i)}
            for i in range(5)
        ]
        selected = select_ensemble_sectors(scores, max_sectors=2)
        assert len(selected) <= 2

    def test_empty_returns_empty(self):
        assert select_ensemble_sectors([]) == []

    def test_all_negative_returns_empty(self):
        scores = [{"category_id": "s1", "name": "X", "ensemble_score": -1.0}]
        assert select_ensemble_sectors(scores) == []

    def test_returns_category_ids(self):
        scores = [{"category_id": "abc123", "name": "DeFi", "ensemble_score": 1.5}]
        selected = select_ensemble_sectors(scores)
        assert "abc123" in selected

    def test_zero_score_excluded(self):
        scores = [{"category_id": "s1", "name": "DeFi", "ensemble_score": 0.0}]
        selected = select_ensemble_sectors(scores)
        assert "s1" not in selected

    def test_order_preserved(self):
        scores = [
            {"category_id": "s3", "name": "C", "ensemble_score": 3.0},
            {"category_id": "s1", "name": "A", "ensemble_score": 1.5},
        ]
        selected = select_ensemble_sectors(scores, max_sectors=2)
        assert selected[0] == "s3"


# ── fetch_narrative_scores tests ──────────────────────────────────────────────

class TestFetchNarrativeScores:
    def _mock_mcp_response(self, narratives_json: str) -> MagicMock:
        mock = MagicMock()
        mock.raise_for_status = MagicMock()
        mock.json.return_value = {
            "result": {
                "content": [{"text": narratives_json}]
            }
        }
        return mock

    def test_returns_dict_on_success(self):
        mock_resp = self._mock_mcp_response(
            '{"narratives": [{"name": "DeFi"}, {"name": "Gaming"}]}'
        )
        with patch("httpx.post", return_value=mock_resp):
            result = fetch_narrative_scores(
                [{"name": "DeFi"}, {"name": "AI"}],
                api_key="testkey",
            )
        assert isinstance(result, dict)

    def test_matched_category_gets_boost(self):
        mock_resp = self._mock_mcp_response(
            '{"narratives": [{"name": "DeFi"}, {"name": "Gaming"}]}'
        )
        with patch("httpx.post", return_value=mock_resp):
            result = fetch_narrative_scores([{"name": "DeFi"}], api_key="testkey")
        assert result.get("DeFi", 0.0) > 0.0

    def test_unmatched_category_stays_zero(self):
        mock_resp = self._mock_mcp_response(
            '{"narratives": [{"name": "Layer2"}]}'
        )
        with patch("httpx.post", return_value=mock_resp):
            result = fetch_narrative_scores([{"name": "DeFi"}], api_key="testkey")
        assert result.get("DeFi", 0.0) == pytest.approx(0.0)

    def test_returns_zeros_on_network_failure(self):
        with patch("httpx.post", side_effect=Exception("network error")):
            result = fetch_narrative_scores([{"name": "DeFi"}], api_key="testkey")
        assert isinstance(result, dict)
        assert result.get("DeFi", 0.0) == pytest.approx(0.0)

    def test_no_api_key_returns_zeros(self):
        result = fetch_narrative_scores([{"name": "DeFi"}], api_key="")
        assert isinstance(result, dict)
        assert result.get("DeFi", 0.0) == pytest.approx(0.0)

    def test_case_insensitive_match(self):
        mock_resp = self._mock_mcp_response(
            '{"narratives": [{"name": "defi"}]}'
        )
        with patch("httpx.post", return_value=mock_resp):
            result = fetch_narrative_scores([{"name": "DeFi"}], api_key="testkey")
        assert result.get("DeFi", 0.0) > 0.0

    def test_all_categories_in_result(self):
        mock_resp = self._mock_mcp_response('{"narratives": []}')
        cats = [{"name": "DeFi"}, {"name": "GameFi"}, {"name": "Layer1"}]
        with patch("httpx.post", return_value=mock_resp):
            result = fetch_narrative_scores(cats, api_key="testkey")
        assert "DeFi" in result
        assert "GameFi" in result
        assert "Layer1" in result

    def test_boost_value_is_0_2(self):
        mock_resp = self._mock_mcp_response(
            '{"narratives": [{"name": "DeFi"}]}'
        )
        with patch("httpx.post", return_value=mock_resp):
            result = fetch_narrative_scores([{"name": "DeFi"}], api_key="key")
        assert result.get("DeFi") == pytest.approx(0.2)

    def test_handles_list_response(self):
        """MCP may return list directly instead of dict with 'narratives' key."""
        mock_resp = self._mock_mcp_response(
            '[{"name": "DeFi"}, {"name": "NFT"}]'
        )
        with patch("httpx.post", return_value=mock_resp):
            result = fetch_narrative_scores([{"name": "DeFi"}], api_key="key")
        assert result.get("DeFi", 0.0) > 0.0

    def test_http_error_returns_zeros(self):
        import httpx as _httpx
        mock = MagicMock()
        mock.raise_for_status.side_effect = _httpx.HTTPStatusError(
            "400", request=MagicMock(), response=MagicMock()
        )
        with patch("httpx.post", return_value=mock):
            result = fetch_narrative_scores([{"name": "DeFi"}], api_key="key")
        assert result.get("DeFi", 0.0) == pytest.approx(0.0)
