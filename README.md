# SECTORFORGE

A CoinMarketCap Strategy Skill that turns category/sector market-cap flows into a backtestable cross-sectional rotation spec, validated walk-forward.

Built for the BNB Hack: AI Trading Agent Edition (CoinMarketCap x Trust Wallet x BNB Chain).

## Run (paper mode, no funds)
```bash
python3.12 -m venv .venv && .venv/bin/pip install -e packages/shared -e packages/sectorforge
cp .env.example .env   # add CMC_API_KEY
.venv/bin/python -m sectorforge.run --paper 2>/dev/null || .venv/bin/python -m sectorforge.run
```

## Tests
```bash
.venv/bin/pytest packages/sectorforge -q
```

## Frontend
```bash
cd apps/sectorforge && npm install && npm run dev
```

See DEMO.md for the full walkthrough.
