"""
shared/universe.py — eligible BEP-20 token universe.

Loads from the committed universe.json (packages/shared/universe.json).
The 149 eligible tokens are keyed by symbol → exact BSC contract address.

CURRENT STATUS: universe.json has 147 of 149 tokens resolved with real BSC
addresses via CoinMarketCap /v2/cryptocurrency/info (BEP-20 contracts only).

2 tokens remain null/confirm=True:
  - H (Humanity Protocol): CMC id=36922, Ethereum-only - no BSC BEP-20 contract.
  - BNBLIFE (币安人生): Chinese token not found in CMC; BSC address unresolvable.

Note: SLX appears twice in the hackathon brief (duplicate), resolved once as
Solstice (id=40047). USDf and USDF are the same Falcon USD token.

# CONFIRM: exact canonical 149-token list from competition organisers via
# registry contract 0x212c61B9B72C95d95BF29CF032F5E5635629Aed5.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

Address = str  # 0x-prefixed EIP-55 checksum BSC contract address

# ── locate universe.json relative to this file ───────────────────────────
_HERE = Path(__file__).parent          # packages/shared/shared/
_JSON_PATH = _HERE.parent / "universe.json"  # packages/shared/universe.json


def _load_json() -> dict:
    if not _JSON_PATH.exists():
        raise FileNotFoundError(
            f"universe.json not found at {_JSON_PATH}. "
            "Make sure packages/shared/universe.json is committed."
        )
    with open(_JSON_PATH) as fh:
        return json.load(fh)


def _build_eligible() -> dict[str, Optional[Address]]:
    raw = _load_json()
    result: dict[str, Optional[Address]] = {}
    for sym, info in raw.items():
        if sym == "_meta":
            continue
        addr = info.get("address")
        result[sym.upper()] = addr  # may be None for unresolved tokens
    return result


# Module-level cache — loaded once at import time.
ELIGIBLE: dict[str, Optional[Address]] = _build_eligible()

# Tokens with confirmed contract addresses only.
ELIGIBLE_RESOLVED: dict[str, Address] = {
    sym: addr for sym, addr in ELIGIBLE.items() if addr is not None
}

# Tokens where the address is still unconfirmed (null in universe.json).
UNCONFIRMED: list[str] = [sym for sym, addr in ELIGIBLE.items() if addr is None]

if UNCONFIRMED:
    logger.info(
        "universe: %d tokens with unresolved BSC address (skipped from execution): %s",
        len(UNCONFIRMED),
        UNCONFIRMED,
    )

# Quote/settlement assets (stablecoins that can be used as SELL side).
_QUOTE_SYMBOLS = {"USDT", "USDC", "FDUSD", "BUSD", "DAI", "USD1"}

# Route-hop-only tokens (not scored positions per competition rules).
_ROUTE_HOP_ONLY = {"WBNB"}


def is_eligible(addr: str) -> bool:
    """
    Return True if the given BSC contract address (case-insensitive) is in the
    eligible universe with a resolved address.
    """
    addr_lower = addr.lower()
    return any(
        a is not None and a.lower() == addr_lower
        for a in ELIGIBLE_RESOLVED.values()
    )


def is_eligible_symbol(symbol: str) -> bool:
    """Return True if the symbol is in the eligible universe (address resolved)."""
    return symbol.upper() in ELIGIBLE_RESOLVED


def quote_assets() -> list[str]:
    """
    Return symbols of in-scope quote/settlement assets (USDT, USDC, FDUSD, etc.).
    Filters to only those with resolved BSC addresses.
    """
    return [s for s in _QUOTE_SYMBOLS if s in ELIGIBLE_RESOLVED or s in ELIGIBLE]


def tradeable_symbols() -> list[str]:
    """
    Non-stablecoin, non-route-hop tokens with resolved addresses.
    These are the tokens the agents actively rotate into/out of.
    """
    return [
        sym
        for sym in ELIGIBLE_RESOLVED
        if sym not in _QUOTE_SYMBOLS and sym not in _ROUTE_HOP_ONLY
    ]


def address_of(symbol: str) -> Optional[Address]:
    """Look up BSC address for a symbol. Returns None if unresolved."""
    return ELIGIBLE.get(symbol.upper())


def symbol_of(addr: str) -> Optional[str]:
    """Reverse lookup: address → symbol."""
    addr_lower = addr.lower()
    for sym, a in ELIGIBLE_RESOLVED.items():
        if a.lower() == addr_lower:
            return sym
    return None
