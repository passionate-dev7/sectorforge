# SectorForge: CMC Category/Sector Rotation Strategy Skill

**unique_name:** sectorforge-sector-rotation-v1
**version:** 1.0.0
**category:** strategy-skill
**cmc_surfaces:** get_global_metrics_latest, trending_crypto_narratives,
                  /v1/cryptocurrency/categories (REST), /v1/cryptocurrency/category (REST)
**erc_standard:** ERC-8183 (skill provider), ERC-8004 (agent identity)

## Description

SectorForge mines CMC category/sector data for cross-sectional market-cap
rate-of-change (ROC), z-scores sectors against each other, and rotates into
the top-performing sector's in-scope BEP-20 tokens.

It is the **only Track-2 skill that mines CMC categories** for sector rotation
— no competitor in the field is using this angle (confirmed via recon W2).

**Factor pipeline:**
1. Fetch all CMC categories via `/v1/cryptocurrency/categories` (market-cap ROC,
   breadth, volume per sector).
2. Z-score category market-cap ROC cross-sectionally (7d window).
3. Compute breadth = fraction of tokens advancing (proxy: avg_price_change).
4. Sector score = ROC z-score + breadth z-score, gated by Fear & Greed regime.
5. Select top-1/2 sectors by score; pick top-N eligible BEP-20 tokens within
   those sectors by 7d momentum × log(volume).
6. Apply lag-entry guard: skip tokens already up >5% in 24h.

## Data Surface Status

| Endpoint | Status | Note |
|----------|--------|------|
| `/v1/cryptocurrency/categories` | Confirmed | Returns category market-cap ROC, breadth, volume |
| `/v1/cryptocurrency/category`   | Confirmed | Returns token list per category |
| `get_global_metrics_latest` MCP | Confirmed | Fear & Greed, BTC dominance |
| `trending_crypto_narratives` MCP | Confirmed | Sector narrative enrichment |
| CMC OHLCV historical | 403 on our tier | **# CONFIRM** — CoinGecko free daily used as fallback |

## Inputs

```json
{
  "fg_override":     "int | null — override Fear & Greed (null = live fetch)",
  "max_categories":  "int — max CMC categories to fetch (default 60)",
  "fetch_tokens":    "bool — fetch per-sector token lists (default true)"
}
```

## Outputs

Returns a `StrategySpec` JSON object (schema: `sectorforge-strategy-spec-v1`).

Example output structure:
```json
{
  "$schema": "sectorforge-strategy-spec-v1",
  "generated_at": "2026-06-20T12:00:00+00:00",
  "regime": { "fear_greed_value": 42, "regime_mode": "NEUTRAL" },
  "sector_scores": [
    {
      "name": "DeFi", "sector_score": 1.85, "roc_7d": 12.3,
      "roc_z": 1.2, "breadth_z": 0.65, "selected": true
    }
  ],
  "token_signals": [
    {
      "symbol": "CAKE", "sector_name": "DeFi", "action": "BUY",
      "momentum_7d": 14.2, "allocation_pct": 11.67,
      "entry": { "action": "BUY", "suggested_allocation_pct": 11.67 },
      "exit": { "take_profit_pct": 12.0, "stop_loss_pct": -11.0, "max_hold_hours": 96 }
    }
  ],
  "portfolio_targets": { "max_positions": 6, "max_total_deployed_pct": 70.0 }
}
```

## Usage

```python
# Via CMC Agent Hub
find_skill(query="sector rotation category market cap momentum")
execute_skill("sectorforge-sector-rotation-v1", {
  "max_categories": 60
})

# Direct Python
from sectorforge.pipeline import run_sectorforge_pipeline
spec = run_sectorforge_pipeline()
```

```bash
# CLI
python -m sectorforge.run
python -m sectorforge.run --signal-only --no-llm
python -m sectorforge.run --fg-override 35
```

## Strategy Rules (Fixed, Not Optimized)

| Rule | Value |
|------|-------|
| Sector ROC window | 7d category market-cap change |
| Cross-sectional z-score | Sectors ranked by z(ROC) + z(breadth) |
| Sectors selected | Top-1/2 with positive composite score |
| Tokens per sector | Top-6 BEP-20 by 7d momentum + log(volume) |
| Lag-entry guard | Skip if +5% in 24h (already chased) |
| Take profit | +12% |
| Stop loss | -11% |
| Max hold | 96 hours |
| Max positions | 6 |
| Max deployed | 70% (30% cash reserve) |
| F&G gate | Suppress at >80, boost at <40 |
| Cost model | 1.40% round-trip (cost_bps=140) |

## Validation

Walk-forward validated on CoinGecko daily OHLCV (CMC historical 403 on tier).
Per-symbol expanding IS/OOS windows. All thresholds fixed before first backtest.
See `reports/walk_forward_report.json` and `reports/walk_forward_summary.md`.

## Environment Variables

```bash
CMC_API_KEY=         # CoinMarketCap Pro API key
OPENROUTER_API_KEY=  # For LLM rationale (openrouter.ai) — optional
OPENROUTER_MODEL=    # Default: anthropic/claude-sonnet-4
```
