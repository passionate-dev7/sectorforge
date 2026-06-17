"""
sectorforge/server.py

FastAPI live rotation API for SectorForge.

Routes:
  GET /health    — liveness check
  GET /spec      — latest strategy_spec.json
  GET /rotation  — live sector rotation (fetches real CMC data)

Launch: python -m sectorforge.serve
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)

# ── Env loader ────────────────────────────────────────────────────────────────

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
            k = k.strip()
            v = v.strip()
            if v and len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
                v = v[1:-1]
            if k and k not in os.environ:
                os.environ[k] = v


_load_env(_BUILD_ENV)

# ── Module-level imports (importable in tests) ────────────────────────────────

from sectorforge.data.cmc_fetcher import (
    get_categories,
    get_fear_greed,
    get_category_tokens,
)
from sectorforge.data.universe import load_universe
from sectorforge.factors.sector_score import (
    SectorSnapshot,
    SectorScore,
    score_sectors,
    select_tokens,
    _safe_float,
)
from sectorforge.factors.regime import classify_regime, regime_to_dict

REPORTS_DIR = Path(__file__).parent.parent / "reports"

# ── App ───────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="SectorForge Rotation API",
    version="1.0.0",
    description=(
        "Live CMC category/sector rotation signals for SectorForge — "
        "Track-2 CMC Strategy Skill. Real data, no mocks."
    ),
)


# ── Routes ────────────────────────────────────────────────────────────────────


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "version": "1.0.0",
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


@app.get("/spec")
async def spec() -> JSONResponse:
    """Return the latest strategy_spec.json from reports/."""
    spec_file = REPORTS_DIR / "strategy_spec.json"
    if not spec_file.exists():
        return JSONResponse(
            status_code=404,
            content={
                "error": "no_spec_yet",
                "hint": "run python -m sectorforge.run first to generate a spec",
            },
        )
    with open(spec_file) as f:
        data = json.load(f)
    return JSONResponse(content=data)


@app.get("/rotation")
async def rotation() -> JSONResponse:
    """
    Live sector rotation: fetch real CMC categories, score sectors,
    return top sectors + target tokens.

    Incorporates ensemble scoring if rolling history is available.
    """
    try:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        # Fetch live data
        categories = get_categories(limit=60)
        fg_value = get_fear_greed()
        universe = load_universe()
        universe_symbols = set(universe.keys())

        # Build snapshots
        snapshots: list[SectorSnapshot] = []
        for cat in categories:
            cat_id = str(cat.get("id", ""))
            name = str(cat.get("name", ""))
            if not cat_id or not name:
                continue
            snapshots.append(
                SectorSnapshot(
                    category_id=cat_id,
                    name=name,
                    num_tokens=int(cat.get("num_tokens", 0) or 0),
                    market_cap=_safe_float(cat.get("market_cap")),
                    volume_24h=_safe_float(cat.get("volume")),
                    roc_7d=_safe_float(cat.get("market_cap_change")),
                    roc_24h=_safe_float(cat.get("market_cap_change")),
                    roc_30d=_safe_float(cat.get("volume_change")),
                    avg_price_change=_safe_float(cat.get("avg_price_change")),
                    tokens=[],
                )
            )

        # Score sectors
        sector_scores = score_sectors(snapshots, fg_value=fg_value)
        regime = classify_regime(fg_value)

        # Try ensemble scoring
        ensemble_available = False
        ensemble_by_name: dict[str, dict] = {}
        try:
            from sectorforge.collect import compute_rolling_zscores
            from sectorforge.ensemble import fetch_narrative_scores, compute_ensemble_score

            history_z = compute_rolling_zscores()
            narrative_boost = fetch_narrative_scores(categories)
            ens = compute_ensemble_score(sector_scores, narrative_boost, history_z)
            ensemble_by_name = {e["name"]: e for e in ens}
            ensemble_available = bool(history_z)
        except Exception as exc:
            log.warning("Ensemble scoring unavailable: %s", exc)

        # Build top_sectors response
        top_sectors = []
        for sc in sector_scores:
            ens_entry = ensemble_by_name.get(sc.name, {})
            top_sectors.append({
                "category_id":        sc.category_id,
                "name":               sc.name,
                "score":              sc.sector_score,
                "roc_7d":             sc.roc_7d,
                "roc_z":              sc.roc_z,
                "breadth":            sc.breadth,
                "volume_24h":         sc.volume_24h,
                "selected":           sc.selected,
                "regime_gated":       sc.regime_gated,
                "ensemble_score":     ens_entry.get("ensemble_score"),
                "narrative_confirmed": ens_entry.get("narrative_confirmed", False),
                "confidence":         ens_entry.get("confidence"),
            })

        # Fetch tokens for selected sectors and build signals
        selected_sectors = [sc for sc in sector_scores if sc.selected]
        tokens_by_sector: dict[str, list[dict]] = {}
        for sc in selected_sectors:
            try:
                tokens = get_category_tokens(sc.category_id, limit=50)
                tokens_by_sector[sc.category_id] = tokens
            except Exception as exc:
                log.warning("Failed to fetch tokens for %s: %s", sc.name, exc)
                tokens_by_sector[sc.category_id] = []

        token_sigs = select_tokens(
            sector_scores=sector_scores,
            tokens_by_sector=tokens_by_sector,
            universe_symbols=universe_symbols,
        )

        target_tokens = [
            {
                "symbol":         s.symbol,
                "cmc_id":         s.cmc_id,
                "sector_name":    s.sector_name,
                "action":         s.action,
                "momentum_7d":    s.momentum_7d,
                "momentum_24h":   s.momentum_24h,
                "volume_24h":     s.volume_24h,
                "token_score":    s.token_score,
                "allocation_pct": s.allocation_pct,
                "confidence":     s.confidence,
                "lag_guard_hit":  s.lag_guard_hit,
            }
            for s in token_sigs
        ]

        return JSONResponse(
            content={
                "generated_at":     now,
                "fear_greed":       fg_value,
                "regime":           regime_to_dict(regime),
                "top_sectors":      top_sectors,
                "target_tokens":    target_tokens,
                "ensemble_available": ensemble_available,
            }
        )

    except Exception as exc:
        log.exception("Rotation endpoint error")
        return JSONResponse(status_code=500, content={"error": str(exc)})
