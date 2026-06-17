"""
sectorforge/ensemble.py

Ensemble sector scoring: combines base cross-sectional score, rolling
history z-scores, and narrative confirmation from CMC MCP.

Ensemble formula (per sector):
  ensemble = 0.5 * base_score + 0.3 * history_z + 0.2 * narrative_flag

Where:
  base_score = sector_score from score_sectors() (single-point cross-sectional)
  history_z  = roc_z_rolling from compute_rolling_zscores() (or base roc_z if no history)
  narrative_flag = 1.0 if sector name matches a trending CMC narrative, else 0.0

This upgrades the single-snapshot factor to a time-series-informed ensemble
with LLM-confirmed narrative alignment.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

import httpx

from sectorforge.factors.sector_score import SectorScore

log = logging.getLogger(__name__)

CMC_MCP_BASE = "https://mcp.coinmarketcap.com/mcp"


# ── Narrative confirmation ─────────────────────────────────────────────────────


def fetch_narrative_scores(
    categories: list[dict],
    api_key: str | None = None,
) -> dict[str, float]:
    """
    Call CMC MCP trending_crypto_narratives and return narrative boost per category.

    Args:
        categories: list of category dicts (must have "name" key)
        api_key: CMC API key (defaults to CMC_API_KEY env var)

    Returns:
        {category_name: 0.2 if narrative match, 0.0 otherwise}
        Returns all-zeros dict on any failure (non-blocking).
    """
    key = api_key or os.environ.get("CMC_API_KEY", "")
    result: dict[str, float] = {str(c.get("name", "")): 0.0 for c in categories}

    if not key:
        log.warning("CMC_API_KEY not set — narrative confirmation disabled")
        return result

    try:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "trending_crypto_narratives",
                "arguments": {},
            },
        }
        resp = httpx.post(
            CMC_MCP_BASE,
            json=payload,
            headers={"X-CMC-MCP-API-KEY": key, "Accept": "application/json"},
            timeout=20,
        )
        resp.raise_for_status()
        raw = resp.json()
        content = raw.get("result", {}).get("content", [])
        text = content[0].get("text", "{}") if content else "{}"
        data = json.loads(text)

        # Extract narrative names from various response shapes
        if isinstance(data, list):
            narratives: list[dict] = data
        else:
            narratives = (
                data.get("narratives")
                or data.get("data")
                or data.get("trends")
                or []
            )

        narrative_names: set[str] = set()
        for n in narratives:
            if isinstance(n, dict):
                name = (n.get("name") or n.get("narrative") or n.get("category") or "").lower()
            elif isinstance(n, str):
                name = n.lower()
            else:
                continue
            if name:
                narrative_names.add(name)

        log.info("Fetched %d trending narratives from CMC MCP", len(narrative_names))

        # Match categories against narratives (case-insensitive, substring match)
        for cat in categories:
            cat_name = str(cat.get("name", ""))
            cat_lower = cat_name.lower()
            matched = False
            for nn in narrative_names:
                if nn in cat_lower or cat_lower in nn:
                    matched = True
                    break
                # Word-level match: any word in cat_name that matches a narrative word
                cat_words = set(cat_lower.split())
                nn_words = set(nn.split())
                if cat_words & nn_words:
                    matched = True
                    break
            result[cat_name] = 0.2 if matched else 0.0

    except Exception as exc:
        log.warning("fetch_narrative_scores failed (%s) — returning zeros", exc)

    return result


# ── Ensemble scoring ─────────────────────────────────────────────────────────


def compute_ensemble_score(
    sector_scores: list[SectorScore],
    narrative_boost: dict[str, float],
    history_zscores: dict[str, dict],
) -> list[dict]:
    """
    Compute ensemble sector scores incorporating base, history, and narrative.

    Args:
        sector_scores:   output of score_sectors()
        narrative_boost: {category_name: 0.0 or 0.2} from fetch_narrative_scores()
        history_zscores: {category_name: {"roc_z_rolling": float, ...}} from compute_rolling_zscores()

    Returns:
        list of dicts sorted descending by ensemble_score:
        [{
            "category_id": str,
            "name": str,
            "base_score": float,
            "narrative_confirmed": bool,
            "history_z_used": float,
            "ensemble_score": float,
            "confidence": "HIGH" | "MEDIUM" | "LOW",
        }]
    """
    results: list[dict] = []

    for sc in sector_scores:
        name = sc.name
        base_score = sc.sector_score

        narrative_conf = narrative_boost.get(name, 0.0)
        narrative_confirmed = narrative_conf > 0

        # Use rolling history z-score if available, else fall back to single-point roc_z
        hist = history_zscores.get(name, {})
        history_z = hist.get("roc_z_rolling", sc.roc_z)

        narrative_flag = 1.0 if narrative_confirmed else 0.0
        ensemble = round(0.5 * base_score + 0.3 * history_z + 0.2 * narrative_flag, 4)

        # Confidence tier
        n_days = hist.get("n_days", 0)
        if narrative_confirmed and n_days >= 3 and ensemble > 0:
            confidence = "HIGH"
        elif ensemble > 0:
            confidence = "MEDIUM"
        else:
            confidence = "LOW"

        results.append({
            "category_id":       sc.category_id,
            "name":              name,
            "base_score":        base_score,
            "narrative_confirmed": narrative_confirmed,
            "history_z_used":    history_z,
            "ensemble_score":    ensemble,
            "confidence":        confidence,
        })

    results.sort(key=lambda x: x["ensemble_score"], reverse=True)
    return results


def select_ensemble_sectors(
    ensemble_scores: list[dict],
    max_sectors: int = 2,
) -> list[str]:
    """
    Select top sectors by ensemble score.

    Returns list of category_ids for sectors with ensemble_score > 0,
    capped at max_sectors.
    """
    selected: list[str] = []
    for s in ensemble_scores:
        if len(selected) >= max_sectors:
            break
        if s.get("ensemble_score", 0.0) > 0:
            selected.append(s["category_id"])
    return selected
