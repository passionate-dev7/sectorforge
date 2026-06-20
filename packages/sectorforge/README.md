# SectorForge

CMC Category/Sector Rotation Strategy Skill for BNB Hack Track 2 + Best Use of CMC Agent Hub.

## What it does

SectorForge mines CoinMarketCap's `/v1/cryptocurrency/categories` endpoint for
sector-level market-cap rate-of-change (ROC), z-scores sectors
cross-sectionally, and rotates into the top-performing sector's eligible BEP-20
tokens.

**Unique angle:** No other Track-2 entry mines CMC categories for sector
rotation — this is the only skill using the category market-cap ROC signal
(confirmed via competitor recon).

## Architecture

```
CMC /categories → SectorSnapshot[] → score_sectors() → SectorScore[]
                                            ↓
         CMC /category (tokens) → select_tokens() → TokenSignal[]
                                            ↓
                              build_spec() → StrategySpec JSON
                                            ↓
                 shared.backtest / CoinGecko OHLCV → walk_forward report
```

## Run

```bash
# From build/
set -a; . .env; set +a

# Live signal + backtest (default)
.venv/bin/python -m sectorforge.run

# Signal only (faster)
.venv/bin/python -m sectorforge.run --signal-only

# Backtest only
.venv/bin/python -m sectorforge.run --backtest-only

# Override F&G
.venv/bin/python -m sectorforge.run --fg-override 35 --no-llm
```

## Test

```bash
.venv/bin/pytest packages/sectorforge -q -p no:cacheprovider
```

## Output

- `packages/sectorforge/reports/strategy_spec.json` — live StrategySpec
- `packages/sectorforge/reports/walk_forward_report.json` — backtest metrics
- `packages/sectorforge/reports/walk_forward_summary.md` — human-readable report

## Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `CMC_API_KEY` | Yes | CoinMarketCap Pro API key |
| `OPENROUTER_API_KEY` | No | For LLM rationale text (falls back to deterministic) |
| `OPENROUTER_MODEL` | No | Default: `anthropic/claude-sonnet-4` |

## Data Sources

| Source | Endpoint | Status |
|--------|----------|--------|
| CMC REST | `/v1/cryptocurrency/categories` | Confirmed |
| CMC REST | `/v1/cryptocurrency/category` | Confirmed |
| CMC MCP | `get_global_metrics_latest` (F&G) | Confirmed |
| CMC MCP | `trending_crypto_narratives` | Confirmed |
| CoinGecko | `/coins/{id}/market_chart` (OHLCV) | Fallback (CMC OHLCV 403 on our tier) |

## Strategy Parameters (Fixed)

| Parameter | Value |
|-----------|-------|
| Sector ROC window | 7d |
| Sectors selected | Top-1/2 by z(ROC) + z(breadth) |
| Max tokens | 6 |
| Take profit | +12% |
| Stop loss | -11% |
| Max hold | 96h |
| Max deployed | 70% |
| Cost model | 1.40% round-trip (cost_bps=140) |
