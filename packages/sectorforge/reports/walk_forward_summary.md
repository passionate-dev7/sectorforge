# SectorForge Walk-Forward Validation Report

**Generated:** 2026-06-21T11:22:00+00:00
**Strategy:** sectorforge-v1 — CMC Category/Sector Rotation
**Cost model:** 1.40% round-trip per trade (simulated)
**Data source:** CoinGecko free daily OHLCV (CMC historical 403 on our tier)
**Symbols tested:** 0

## Data Warning

**CoinGecko OHLCV returned insufficient data for walk-forward validation.**

This is expected when running without cached data or when CoinGecko
rate-limits the request. The live sector signal (StrategySpec) is still
valid — only the historical backtest is affected.

To populate the backtest: re-run `python -m sectorforge.run` (data caches
after first successful fetch, TTL 12h).


## Edge Confirmation

Edge confirmed: **NO**
(threshold: Sharpe>0.5, CAGR>10%, Hit>45%, MaxDD<25%)

## Strategy Rules (Fixed, Not Optimized)

| Rule | Value |
|------|-------|
| Factor | Sector cap ROC z-score (7d) + breadth z-score |
| Sector selection | Top-1/2 sectors by composite score |
| Token selection | Top-6 BEP-20 by 7d momentum + log(volume) |
| Entry | Lag-entry guard: skip if +5% in 24h |
| Take profit | +12% |
| Stop loss | -11% |
| Max hold | 96 hours |
| Max positions | 6 |
| Max deployed | 70% (30% cash reserve) |
| F&G gate | Suppress >80, boost <40 |
| Cost model | 1.40% round-trip per trade |

## Data Surface Notes

- **CMC categories**: `/v1/cryptocurrency/categories` — confirmed, returns market-cap ROC
- **CMC category tokens**: `/v1/cryptocurrency/category` — confirmed, returns token list
- **CMC F&G**: `get_global_metrics_latest` MCP tool — confirmed
- **CMC OHLCV**: 403 on our API tier — CoinGecko daily fallback used
  `# CONFIRM` CMC OHLCV access for production upgrade

*SectorForge is the only Track-2 skill mining CMC categories for sector rotation.*
