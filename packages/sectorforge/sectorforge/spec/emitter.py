"""
sectorforge/spec/emitter.py

StrategySpec emitter for SectorForge.

All numeric fields (sector scores, allocations, momentum) are set
deterministically by the factor engine. The LLM (via OpenRouter) adds only
the 'rationale' field per token signal in natural language.

If OPENROUTER_API_KEY is not set, a deterministic rationale builder runs
instead so tests and dry-runs work without an API key.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jsonschema

from sectorforge.factors.sector_score import SectorScore, TokenSignal
from sectorforge.factors.regime import RegimeContext, regime_to_dict

log = logging.getLogger(__name__)

SCHEMA_PATH    = Path(__file__).parent / "schema" / "strategy_spec.json"
DEFAULT_MODEL  = "anthropic/claude-sonnet-4"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"

with open(SCHEMA_PATH) as _f:
    _SPEC_SCHEMA = json.load(_f)


# ── Deterministic rationale (no LLM) ────────────────────────────────────────

def _deterministic_rationale(sig: TokenSignal, sector_score: float, fg_value: int) -> str:
    if sig.action == "AVOID" and sig.lag_guard_hit:
        return (
            f"{sig.symbol} already up {sig.momentum_24h:+.1f}% in 24h — "
            f"lag-entry guard triggered; sector {sig.sector_name} is rotating "
            f"but this token missed the entry window. F&G={fg_value}."
        )
    if sig.action == "AVOID":
        return (
            f"{sig.symbol} in sector {sig.sector_name} shows negative momentum "
            f"(7d: {sig.momentum_7d:+.1f}%) despite sector rotation signal. "
            f"Token-level weakness keeps it as AVOID. F&G={fg_value}."
        )
    return (
        f"Sector {sig.sector_name} ranks top by market-cap ROC z-score "
        f"(sector_score={sector_score:+.2f}); {sig.symbol} leads with "
        f"7d momentum {sig.momentum_7d:+.1f}% and ${sig.volume_24h:,.0f} 24h volume. "
        f"F&G={fg_value}."
    )


def _llm_rationale(sig: TokenSignal, sector_score: float, fg_value: int) -> str:
    """Generate rationale via OpenRouter → claude-sonnet-4. Falls back to deterministic."""
    from openai import OpenAI

    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        return _deterministic_rationale(sig, sector_score, fg_value)

    model = os.environ.get("OPENROUTER_MODEL", DEFAULT_MODEL)
    prompt = (
        "You are SectorForge, a sector-rotation strategy signal emitter.\n"
        "Write ONE sentence (max 60 words) explaining why this token is selected.\n"
        "Input:\n"
        f"  token: {sig.symbol}\n"
        f"  sector: {sig.sector_name} (sector_score={sector_score:+.2f})\n"
        f"  action: {sig.action}\n"
        f"  momentum_7d: {sig.momentum_7d:+.1f}%\n"
        f"  momentum_24h: {sig.momentum_24h:+.1f}%\n"
        f"  volume_24h: ${sig.volume_24h:,.0f}\n"
        f"  lag_guard_hit: {sig.lag_guard_hit}\n"
        f"  regime: F&G={fg_value}\n"
        "Output: rationale sentence only. No JSON, no bullet points."
    )

    try:
        client = OpenAI(api_key=api_key, base_url=OPENROUTER_BASE)
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=100,
            temperature=0.3,
        )
        return (resp.choices[0].message.content or "").strip()
    except Exception as exc:
        log.warning("LLM rationale failed for %s: %s", sig.symbol, exc)
        return _deterministic_rationale(sig, sector_score, fg_value)


# ── Spec builder ─────────────────────────────────────────────────────────────

def build_spec(
    regime:        RegimeContext,
    sector_scores: list[SectorScore],
    token_signals: list[TokenSignal],
    backtest_ref:  dict | None = None,
    use_llm:       bool = True,
) -> dict:
    """
    Build and validate a SectorForge StrategySpec JSON dict.

    All numeric fields are deterministic. Only 'rationale' fields may
    involve the LLM (deterministic fallback always available).

    Returns validated StrategySpec dict (raises ValueError on schema error).
    """
    now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Sector score objects → dicts
    sector_dicts = [
        {
            "category_id":  sc.category_id,
            "name":         sc.name,
            "roc_7d":       round(sc.roc_7d, 4),
            "roc_z":        round(sc.roc_z, 4),
            "breadth":      round(sc.breadth, 4),
            "breadth_z":    round(sc.breadth_z, 4),
            "sector_score": sc.sector_score,
            "volume_24h":   sc.volume_24h,
            "regime_gated": sc.regime_gated,
            "selected":     sc.selected,
        }
        for sc in sector_scores
    ]

    # Token signal objects → dicts with rationale
    signal_dicts = []
    for sig in token_signals:
        # Find the sector_score for this signal's sector
        sector_z = next(
            (sc.sector_score for sc in sector_scores if sc.name == sig.sector_name),
            0.0,
        )

        try:
            rationale = (
                _llm_rationale(sig, sector_z, regime.fg_value)
                if use_llm
                else _deterministic_rationale(sig, sector_z, regime.fg_value)
            )
        except Exception as exc:
            log.warning("Rationale generation failed for %s: %s", sig.symbol, exc)
            rationale = _deterministic_rationale(sig, sector_z, regime.fg_value)

        signal_dicts.append({
            "symbol":         sig.symbol,
            "cmc_id":         sig.cmc_id,
            "sector_name":    sig.sector_name,
            "momentum_7d":    sig.momentum_7d,
            "momentum_24h":   sig.momentum_24h,
            "volume_24h":     sig.volume_24h,
            "token_score":    sig.token_score,
            "allocation_pct": sig.allocation_pct,
            "action":         sig.action,
            "confidence":     sig.confidence,
            "lag_guard_hit":  sig.lag_guard_hit,
            "rationale":      rationale,
            "entry": {
                "action":                   sig.action,
                "entry_type":               "MARKET",
                "suggested_allocation_pct": sig.allocation_pct,
            },
            "exit": {
                "take_profit_pct": 12.0,
                "stop_loss_pct":  -11.0,
                "max_hold_hours":  96,
                "invalidation":    "sector_score drops below 0 or sector rank reverses",
            },
        })

    active_buy_count = sum(1 for s in token_signals if s.action == "BUY")
    total_deployed   = sum(s.allocation_pct for s in token_signals if s.action == "BUY")

    spec: dict[str, Any] = {
        "$schema":      "sectorforge-strategy-spec-v1",
        "generated_at": now_utc,
        "regime":       regime_to_dict(regime),
        "sector_scores":     sector_dicts,
        "token_signals":     signal_dicts,
        "portfolio_targets": {
            "max_positions":          6,
            "max_total_deployed_pct": 70.0,
            "cash_reserve_pct":       30.0,
            "active_signal_count":    active_buy_count,
            "total_deployed_pct":     round(total_deployed, 2),
        },
    }

    if backtest_ref:
        spec["backtest_reference"] = backtest_ref

    # Schema validation
    try:
        jsonschema.validate(spec, _SPEC_SCHEMA)
    except jsonschema.ValidationError as exc:
        raise ValueError(f"StrategySpec schema validation failed: {exc.message}") from exc

    return spec
