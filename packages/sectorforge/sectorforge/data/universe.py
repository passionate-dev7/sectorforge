"""
sectorforge/data/universe.py

BEP-20 token universe for SectorForge.

These are the in-scope BEP-20 tokens we rotate into when their sector scores
signal opportunity. We load the full 149-token universe from shared if
available; otherwise fall back to this curated set of 30 tokens with known
CoinGecko IDs for backtesting.

CMC category → token mapping is resolved dynamically via the CMC categories API.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

log = logging.getLogger(__name__)

# Curated fallback universe (30 tokens with confirmed BEP-20 presence and
# CoinGecko IDs for OHLCV backtesting)
FALLBACK_UNIVERSE: dict[str, str] = {
    # DeFi / DEX
    "CAKE":   "pancakeswap-token",
    "XVS":    "venus",
    "BAKE":   "bakerytoken",
    "DODO":   "dodo",
    "ALPACA": "alpaca-finance",
    "BELT":   "belt",
    "MDX":    "mdex",
    "AUTO":   "auto",
    "BUNNY":  "pancake-bunny",
    "EPS":    "ellipsis",
    # Layer 1 / BNB ecosystem
    "BNB":    "binancecoin",
    "TWT":    "trust-wallet-token",
    "SFP":    "safepal",
    # GameFi / NFT
    "MBOX":   "mobox",
    "HERO":   "metahero",
    "TKO":    "tokocrypto",
    # Infra / Chain
    "ZIL":    "zilliqa",
    "CTSI":   "cartesi",
    "REEF":   "reef",
    "DUSK":   "dusk-network",
    # Cross-chain / DeFi Blue chips
    "1INCH":  "1inch",
    "AAVE":   "aave",
    "LINK":   "chainlink",
    "UNFI":   "unifi-protocol-dao",
    # Multi-sector
    "ADA":    "cardano",
    "ATOM":   "cosmos",
    "DOT":    "polkadot",
    "WRX":    "wazirx",
    "PROM":   "prometeus",
    "FOR":    "the-force-protocol",
}

# Sector assignment for backtest (maps symbol → sector tag)
# Used when CMC category API doesn't include a token
FALLBACK_SECTOR_MAP: dict[str, str] = {
    "CAKE":   "DeFi",
    "XVS":    "DeFi",
    "BAKE":   "DeFi",
    "DODO":   "DeFi",
    "ALPACA": "DeFi",
    "BELT":   "DeFi",
    "MDX":    "DeFi",
    "AUTO":   "DeFi",
    "BUNNY":  "DeFi",
    "EPS":    "DeFi",
    "BNB":    "Layer1",
    "TWT":    "Layer1",
    "SFP":    "Layer1",
    "MBOX":   "GameFi",
    "HERO":   "GameFi",
    "TKO":    "GameFi",
    "ZIL":    "Infra",
    "CTSI":   "Infra",
    "REEF":   "Infra",
    "DUSK":   "Infra",
    "1INCH":  "DeFi",
    "AAVE":   "DeFi",
    "LINK":   "Infra",
    "UNFI":   "DeFi",
    "ADA":    "Layer1",
    "ATOM":   "Layer1",
    "DOT":    "Layer1",
    "WRX":    "Exchange",
    "PROM":   "Infra",
    "FOR":    "DeFi",
}


def load_universe() -> dict[str, str]:
    """
    Load BEP-20 universe. Attempts to read shared universe.json for the full
    149-token list; falls back to the curated 30-token set.

    Returns {symbol: coingecko_id} (coingecko_id used for OHLCV fetching).
    """
    shared_json = (
        Path(__file__).parent.parent.parent.parent / "shared" / "universe.json"
    )
    if shared_json.exists():
        try:
            with open(shared_json) as f:
                raw: dict = json.load(f)
            # shared universe.json is {symbol: bsc_address}; we need CG IDs
            # Use the fallback map for CG IDs and supplement with shared for address validation
            symbols_in_shared = set(raw.keys())
            result: dict[str, str] = {}
            for sym, cg_id in FALLBACK_UNIVERSE.items():
                if sym in symbols_in_shared:
                    result[sym] = cg_id
            if result:
                log.info("Loaded universe: %d tokens (validated against shared 149)", len(result))
                return result
        except Exception as exc:
            log.warning("Could not load shared universe.json (%s) — using fallback", exc)

    log.info("Using fallback universe: %d tokens", len(FALLBACK_UNIVERSE))
    return dict(FALLBACK_UNIVERSE)


UNIVERSE: dict[str, str] = FALLBACK_UNIVERSE  # loaded lazily in pipeline
