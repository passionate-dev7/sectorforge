"""
sectorforge/factors/sector_score.py

Sector scoring factor per PRD 07.

Factor logic:
  1. Per-sector cap ROC (rate-of-change) over 7d window
     roc_7d = percent_change_7d (from CMC categories API)
  2. Breadth = fraction of sector tokens advancing (percent_change_24h > 0)
  3. Sector score = z(roc_7d) + breadth_z
     where z() is cross-sectional z-score across all sectors
  4. F&G regime gate: suppress signals in extreme greed (F&G > 80);
     boost in fear (F&G < 25)

Token selection:
  Top-N tokens in winning sectors by momentum (percent_change_7d) + liquidity
  (volume_24h), filtered to in-scope BEP-20 universe.
"""
from __future__ import annotations

import math
import logging
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

log = logging.getLogger(__name__)

# ── Constants (fixed, not optimized) ────────────────────────────────────────

SECTOR_ROC_WINDOW    = "24h"     # CMC categories API returns market_cap_change (24h); labeled accurately
BREAK_EVEN_PCT       = 1.7       # minimum expected move to cover 1.4% round-trip cost + slippage
MIN_TOKENS_IN_SECTOR = 3         # sectors with < 3 tokens are excluded
MIN_SECTOR_VOLUME    = 1_000_000 # $1M minimum 24h volume to be active sector
BREADTH_ADVANCING    = 0.0       # % price change threshold to count as "advancing"
SECTOR_SCORE_THRESHOLD = 0.0     # sector_score must be positive to be a candidate
MAX_SECTORS_SELECTED = 2         # top-K sectors to rotate into
TOP_N_TOKENS         = 6         # max tokens selected from winning sectors
MOMENTUM_WEIGHT      = 0.6       # weight for 7d momentum in token scoring
LIQUIDITY_WEIGHT     = 0.4       # weight for log(volume) in token scoring
LAG_GUARD_PCT        = 5.0       # skip tokens up >5% on entry (lag-entry guard)
MIN_SECTOR_SCORE_Z   = 0.0       # cross-sectional z-score threshold


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass
class SectorSnapshot:
    """Raw CMC category data for one sector."""
    category_id:       str
    name:              str
    num_tokens:        int
    market_cap:        float        # USD
    volume_24h:        float        # USD
    roc_7d:            float        # NOTE: actually 24h market_cap_change — CMC categories API
                                    # does not expose 7d ROC on the list endpoint. Kept as field
                                    # name for schema compat; use roc_24h for display truth.
    roc_24h:           float        # 24h market-cap % ROC (primary factor, same source as roc_7d)
    roc_30d:           float        # volume_change used as secondary proxy
    avg_price_change:  float        # average token price change 24h
    tokens:            list[dict]   # raw token list from /category endpoint (may be [])


@dataclass
class SectorScore:
    """Computed score for one sector after cross-sectional normalization."""
    category_id:    str
    name:           str
    roc_7d:         float           # actual 24h ROC (field kept for schema compat)
    roc_z:          float           # cross-sectional z-score of roc_24h
    breadth:        float           # fraction of tokens advancing
    breadth_z:      float           # cross-sectional z-score of breadth
    sector_score:   float           # roc_z + breadth_z (composite)
    volume_24h:     float
    regime_gated:   bool            # True if score was suppressed by regime
    selected:       bool            # True if this sector was chosen for rotation


@dataclass
class TokenSignal:
    """Rotation signal for a specific token within a selected sector."""
    symbol:           str
    cmc_id:           int
    sector_name:      str
    momentum_7d:      float         # percent_change_7d
    momentum_24h:     float         # percent_change_24h
    volume_24h:       float         # USD volume
    token_score:      float         # composite momentum + liquidity score
    allocation_pct:   float         # suggested portfolio allocation
    action:           str           # "BUY" | "HOLD" | "AVOID"
    lag_guard_hit:    bool          # True if price already pumped > LAG_GUARD_PCT
    confidence:       str           # "HIGH" | "MEDIUM" | "LOW"
    rationale:        str           # filled by spec emitter


# ── Cross-sectional z-score ───────────────────────────────────────────────────

def _cross_z(values: list[float]) -> list[float]:
    """Compute cross-sectional z-scores for a list of values."""
    if len(values) < 2:
        return [0.0] * len(values)
    arr = np.array(values, dtype=float)
    mean = float(arr.mean())
    std  = float(arr.std())
    if std < 1e-9:
        return [0.0] * len(values)
    return [(v - mean) / std for v in values]


def _safe_float(v: object, default: float = 0.0) -> float:
    try:
        return float(v) if v is not None else default
    except (TypeError, ValueError):
        return default


# ── Sector scoring ────────────────────────────────────────────────────────────

def score_sectors(
    snapshots:  list[SectorSnapshot],
    fg_value:   int,
) -> list[SectorScore]:
    """
    Compute cross-sectional sector scores and apply F&G regime gate.

    Args:
        snapshots: list of SectorSnapshot from CMC categories
        fg_value:  Fear & Greed 0-100

    Returns: list of SectorScore (sorted descending by sector_score)
    """
    # Filter to active sectors (minimum tokens + volume)
    active = [
        s for s in snapshots
        if s.num_tokens >= MIN_TOKENS_IN_SECTOR
        and s.volume_24h >= MIN_SECTOR_VOLUME
    ]
    if not active:
        log.warning("No active sectors after filtering — returning empty list")
        return []

    # Extract roc_7d and breadth per sector
    roc_values = [s.roc_7d for s in active]

    # Breadth: use avg_price_change as proxy for fraction-advancing
    # avg_price_change > 0 already implies majority advancing
    # Normalise to [0, 1]: map avg_price_change to 0.5 + change/10 clamped
    breadth_values = [
        min(max(0.5 + s.avg_price_change / 20.0, 0.0), 1.0) for s in active
    ]

    # Cross-sectional z-scores
    roc_z_list  = _cross_z(roc_values)
    brd_z_list  = _cross_z(breadth_values)

    scores: list[SectorScore] = []
    for i, s in enumerate(active):
        roc_z  = roc_z_list[i]
        brd_z  = brd_z_list[i]
        raw_score = roc_z + brd_z

        # F&G regime gate
        gated = False
        gated_score = raw_score
        if fg_value > 80:
            # Extreme greed: suppress aggressive rotation
            gated_score = raw_score * 0.4
            gated = True
        elif fg_value < 20:
            # Extreme fear: reduce position sizing but allow entry in strong sectors
            gated_score = raw_score * 0.7
            gated = True
        # Fear zone (20-40): slight boost to contrarian rotation
        elif fg_value < 40:
            gated_score = raw_score * 1.1

        scores.append(SectorScore(
            category_id=s.category_id,
            name=s.name,
            roc_7d=s.roc_7d,
            roc_z=roc_z,
            breadth=breadth_values[i],
            breadth_z=brd_z,
            sector_score=round(gated_score, 4),
            volume_24h=s.volume_24h,
            regime_gated=gated,
            selected=False,
        ))

    # Sort descending; mark top-K as selected (only positive scores)
    scores.sort(key=lambda x: x.sector_score, reverse=True)
    selected_count = 0
    for sc in scores:
        if selected_count >= MAX_SECTORS_SELECTED:
            break
        if sc.sector_score > SECTOR_SCORE_THRESHOLD:
            sc.selected = True
            selected_count += 1

    return scores


# ── Token selection within winning sectors ────────────────────────────────────

def select_tokens(
    sector_scores: list[SectorScore],
    tokens_by_sector: dict[str, list[dict]],
    universe_symbols: set[str],
    max_tokens: int = TOP_N_TOKENS,
    regime: "Optional[object]" = None,
) -> list[TokenSignal]:
    """
    From winning sectors, pick top-N eligible BEP-20 tokens by momentum + liquidity.

    Args:
        sector_scores:     output of score_sectors()
        tokens_by_sector:  {category_id: [token_dicts from CMC /category]}
        universe_symbols:  set of BEP-20 symbols we're allowed to trade
        max_tokens:        total cap on selected tokens across all sectors

    Returns: list of TokenSignal sorted by token_score descending
    """
    selected_sectors = [sc for sc in sector_scores if sc.selected]
    if not selected_sectors:
        log.info("No sectors selected — no token signals emitted")
        return []

    candidate_signals: list[TokenSignal] = []

    for sc in selected_sectors:
        tokens = tokens_by_sector.get(sc.category_id, [])
        if not tokens:
            log.info("No tokens fetched for sector %s — skipping token selection", sc.name)
            continue

        for tok in tokens:
            sym = str(tok.get("symbol", "")).upper()
            if sym not in universe_symbols:
                continue  # not in BEP-20 eligible universe

            cmc_id   = int(tok.get("id", 0) or 0)
            p7d      = _safe_float(tok.get("percent_change_7d") or tok.get("quote", {}).get("USD", {}).get("percent_change_7d"))
            p24h     = _safe_float(tok.get("percent_change_24h") or tok.get("quote", {}).get("USD", {}).get("percent_change_24h"))
            vol      = _safe_float(tok.get("volume_24h") or tok.get("quote", {}).get("USD", {}).get("volume_24h"))

            # Lag-entry guard: skip if already up > LAG_GUARD_PCT in 24h
            lag_hit = p24h > LAG_GUARD_PCT

            # Break-even filter: minimum expected move must exceed round-trip cost
            # 1.4% round-trip + slippage = 1.7% minimum required move
            below_breakeven = p7d < BREAK_EVEN_PCT

            # Composite token score: momentum + log-liquidity
            log_vol = math.log1p(max(vol, 0))
            tok_score = MOMENTUM_WEIGHT * p7d + LIQUIDITY_WEIGHT * log_vol

            # Confidence tier
            if tok_score > 8 and not lag_hit and not below_breakeven:
                conf = "HIGH"
            elif tok_score > 3 and not below_breakeven:
                conf = "MEDIUM"
            else:
                conf = "LOW"

            if lag_hit or tok_score < 0 or below_breakeven:
                action = "AVOID"
            else:
                action = "BUY"

            candidate_signals.append(TokenSignal(
                symbol=sym,
                cmc_id=cmc_id,
                sector_name=sc.name,
                momentum_7d=round(p7d, 4),
                momentum_24h=round(p24h, 4),
                volume_24h=round(vol, 2),
                token_score=round(tok_score, 4),
                allocation_pct=0.0,  # set after final selection
                action=action,
                lag_guard_hit=lag_hit,
                confidence=conf,
                rationale="",  # filled by emitter
            ))

    # Sort by token_score descending; deduplicate by symbol
    seen: set[str] = set()
    deduped: list[TokenSignal] = []
    for sig in sorted(candidate_signals, key=lambda x: x.token_score, reverse=True):
        if sig.symbol not in seen:
            seen.add(sig.symbol)
            deduped.append(sig)

    # Cap at max_tokens
    final = deduped[:max_tokens]

    # Assign allocations (equal weight, max 70% total deployed, ≤ 11.7% per token)
    # Apply regime.size_multiplier to scale allocations up/down based on market regime
    size_mult = 1.0
    if regime is not None and hasattr(regime, "size_multiplier"):
        size_mult = float(regime.size_multiplier)

    buy_signals = [s for s in final if s.action == "BUY"]
    n_buy = len(buy_signals)
    if n_buy > 0:
        max_total_pct = 70.0
        per_token = min(max_total_pct / n_buy, 70.0 / max(TOP_N_TOKENS, 1))
        # Scale allocation by regime size multiplier (e.g. 0.4x in extreme greed, 1.1x in fear)
        per_token = per_token * size_mult
        for sig in final:
            if sig.action == "BUY":
                sig.allocation_pct = round(per_token, 2)

    return final
