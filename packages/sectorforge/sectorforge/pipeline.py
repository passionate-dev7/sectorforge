"""
sectorforge/pipeline.py

Main SectorForge pipeline: CMC categories → sector scores → token signals → StrategySpec.

This is the callable entry point for CMC Agent Hub execute_skill invocations.
"""
from __future__ import annotations

import logging
from typing import Optional

from sectorforge.data.cmc_fetcher import (
    get_categories,
    get_category_tokens,
    get_fear_greed,
    get_trending_narratives,
)
from sectorforge.data.universe import load_universe, FALLBACK_SECTOR_MAP
from sectorforge.factors.sector_score import (
    SectorSnapshot,
    score_sectors,
    select_tokens,
    _safe_float,
)
from sectorforge.factors.regime import classify_regime
from sectorforge.spec.emitter import build_spec

log = logging.getLogger(__name__)


def run_sectorforge_pipeline(
    fg_override:      int | None = None,
    max_categories:   int        = 60,
    fetch_tokens:     bool       = True,
    use_llm:          bool       = True,
    backtest_ref:     dict | None = None,
) -> dict:
    """
    Full SectorForge pipeline:

    1. Fetch CMC categories (market-cap ROC, breadth proxy, volume)
    2. Fetch F&G index for regime gate
    3. Score sectors cross-sectionally (ROC z-score + breadth z-score)
    4. Select top-1/2 sectors; pick top-N BEP-20 tokens by momentum + liquidity
    5. Emit StrategySpec JSON (deterministic numeric fields; optional LLM rationale)

    Returns: validated StrategySpec dict
    """
    # ── 1. Load universe ──────────────────────────────────────────────────────
    universe = load_universe()
    universe_symbols = set(universe.keys())
    log.info("Universe: %d BEP-20 tokens", len(universe_symbols))

    # ── 2. Fetch CMC categories ───────────────────────────────────────────────
    log.info("Fetching CMC categories (limit=%d)...", max_categories)
    raw_categories = get_categories(limit=max_categories)
    log.info("Fetched %d categories", len(raw_categories))

    # ── 3. F&G regime ────────────────────────────────────────────────────────
    if fg_override is not None:
        fg_value = int(fg_override)
        log.info("F&G override: %d", fg_value)
    else:
        log.info("Fetching live F&G value...")
        fg_value = get_fear_greed()
        log.info("F&G value: %d", fg_value)

    regime = classify_regime(fg_value)

    # ── 4. Fetch trending narratives (enrichment, non-blocking) ──────────────
    try:
        narratives = get_trending_narratives()
        log.info("Trending narratives: %d items", len(narratives))
    except Exception as exc:
        log.warning("Trending narratives fetch failed (%s) — proceeding without", exc)
        narratives = []

    # Build narrative name set for sector matching
    narrative_names: set[str] = set()
    for n in narratives:
        name = (
            n.get("name") or n.get("narrative") or n.get("category") or ""
        ).lower()
        if name:
            narrative_names.add(name)

    # ── 5. Build SectorSnapshot objects from CMC categories ──────────────────
    snapshots: list[SectorSnapshot] = []
    for cat in raw_categories:
        cat_id   = str(cat.get("id", ""))
        name     = str(cat.get("name", ""))
        if not cat_id or not name:
            continue

        # CMC categories API actual field mapping (CONFIRMED 2026-06-20):
        #   "volume"           = 24h USD volume (not "volume_24h")
        #   "market_cap"       = current USD market cap
        #   "market_cap_change"= 24h market-cap % ROC (primary factor)
        #   "volume_change"    = 24h volume % change
        #   "avg_price_change" = avg token price change (breadth proxy)
        # NOTE: CMC /v1/cryptocurrency/categories does NOT expose 7d ROC on the list endpoint.
        # We use 24h market_cap_change as primary ROC factor, accurately labeled below.
        num_tokens   = int(cat.get("num_tokens", 0) or 0)
        market_cap   = _safe_float(cat.get("market_cap"))
        volume_24h   = _safe_float(cat.get("volume"))           # "volume" not "volume_24h"
        # roc_24h is the actual factor used. roc_7d is set equal for schema compatibility;
        # see sector_score.py SECTOR_ROC_WINDOW = "24h" for correct display label.
        roc_24h      = _safe_float(cat.get("market_cap_change"))  # 24h ROC — best available from list endpoint
        roc_7d       = roc_24h                                     # same source; schema compat alias
        roc_30d      = _safe_float(cat.get("volume_change"))    # vol change as secondary proxy
        avg_price_chg = _safe_float(cat.get("avg_price_change"))

        snapshots.append(SectorSnapshot(
            category_id=cat_id,
            name=name,
            num_tokens=num_tokens,
            market_cap=market_cap,
            volume_24h=volume_24h,
            roc_7d=roc_7d,
            roc_24h=roc_24h,
            roc_30d=roc_30d,
            avg_price_change=avg_price_chg,
            tokens=[],  # populated below if fetch_tokens=True
        ))

    log.info("Built %d sector snapshots", len(snapshots))

    # ── 6. Score sectors ──────────────────────────────────────────────────────
    sector_scores = score_sectors(snapshots, fg_value=fg_value)
    selected_sectors = [sc for sc in sector_scores if sc.selected]
    log.info(
        "Sector scores computed. Top sectors: %s",
        [sc.name for sc in selected_sectors],
    )

    # ── 7. Fetch tokens for selected sectors ──────────────────────────────────
    tokens_by_sector: dict[str, list[dict]] = {}
    if fetch_tokens and selected_sectors:
        for sc in selected_sectors:
            log.info("Fetching tokens for sector: %s (id=%s)", sc.name, sc.category_id)
            try:
                tokens = get_category_tokens(sc.category_id, limit=100)
                tokens_by_sector[sc.category_id] = tokens
                log.info("  Got %d tokens", len(tokens))
            except Exception as exc:
                log.warning("  Failed to fetch tokens for %s: %s", sc.name, exc)
                tokens_by_sector[sc.category_id] = []

    # ── 8. Fallback: use universe symbols if no tokens fetched ───────────────
    # If CMC category tokens aren't available, synthesize minimal token dicts
    # from the universe with sector assignment from FALLBACK_SECTOR_MAP
    if not any(tokens_by_sector.values()) and selected_sectors:
        log.info("No tokens from CMC category API — using universe + fallback sector map")
        for sc in selected_sectors:
            fallback_tokens = []
            for sym in universe_symbols:
                if FALLBACK_SECTOR_MAP.get(sym, "") == sc.name:
                    fallback_tokens.append({
                        "symbol": sym,
                        "id": 0,
                        "percent_change_7d": 0.0,
                        "percent_change_24h": 0.0,
                        "volume_24h": 1_000_000.0,  # default liquidity
                    })
            tokens_by_sector[sc.category_id] = fallback_tokens

    # ── 9. Select tokens ──────────────────────────────────────────────────────
    token_signals = select_tokens(
        sector_scores=sector_scores,
        tokens_by_sector=tokens_by_sector,
        universe_symbols=universe_symbols,
    )
    log.info(
        "Token signals: %d total, %d BUY",
        len(token_signals),
        sum(1 for s in token_signals if s.action == "BUY"),
    )

    # ── 10. Emit StrategySpec ─────────────────────────────────────────────────
    spec = build_spec(
        regime=regime,
        sector_scores=sector_scores,
        token_signals=token_signals,
        backtest_ref=backtest_ref,
        use_llm=use_llm,
    )

    return spec
