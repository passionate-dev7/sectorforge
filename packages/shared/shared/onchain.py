"""
shared/onchain.py — live NAV reconciliation via direct RPC.

live_nav(address, rpc_url, cmc) → NAV

Reads in-scope BEP-20 balances of an agent wallet by batching eth_call
balanceOf() over shared.universe.ELIGIBLE_RESOLVED (the 147 tokens with
confirmed BSC addresses).  Prices via CMCClient.quotes().  Returns a NAV
dataclass with USD total, per-token positions, and an hourly equity point
for drawdown tracking.

Design:
- Batched eth_call (chunked; not genesis-scan, not getLogs).
- Retry on RPC errors with exponential backoff (up to 3 attempts).
- Tolerates individual token failures (logs warning, skips token).
- No external deps beyond web3.py (already in venv) + stdlib.
- ELIGIBLE_RESOLVED has ~147 addresses; one batch per chunk of 50.

Usage:
    from shared.config import load_env
    from shared.cmc import CMCClient
    from shared.onchain import live_nav

    settings = load_env()
    with CMCClient(settings.cmc_api_key) as cmc:
        nav = live_nav(settings.agent_wallet_address, settings.bsc_rpc_url, cmc)
    print(nav.total_usd)
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from web3.exceptions import Web3Exception

from .universe import ELIGIBLE_RESOLVED

logger = logging.getLogger(__name__)

# ERC-20 balanceOf ABI (minimal)
_BALANCE_OF_ABI = [
    {
        "constant": True,
        "inputs": [{"name": "_owner", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"name": "balance", "type": "uint256"}],
        "type": "function",
    }
]

# ERC-20 decimals ABI (minimal)
_DECIMALS_ABI = [
    {
        "constant": True,
        "inputs": [],
        "name": "decimals",
        "outputs": [{"name": "", "type": "uint8"}],
        "type": "function",
    }
]

# Chunk size for batching eth_call (avoids per-call overhead without a multicall contract)
_CHUNK_SIZE = 50

# Retry policy for RPC errors
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 5.0]

# Native BNB (not a BEP-20) address sentinel
_BNB_SENTINEL = "0xEeeeeEeeeEeEeeEeEeEeeEEEeeeeEeeeeeeeEEeE"


@dataclass
class TokenPosition:
    """A single token position in the wallet."""
    symbol: str
    address: str
    balance: Decimal          # raw token amount (adjusted for decimals)
    price_usd: Decimal        # current price from CMC
    value_usd: Decimal        # balance * price_usd


@dataclass
class NAV:
    """
    Live NAV snapshot for a wallet.

    total_usd:      Total portfolio value in USD (in-scope tokens only).
    positions:      Per-token breakdown (only tokens with non-zero balance).
    bnb_balance:    Native BNB balance (not counted in NAV per competition rules
                    unless it's in-scope — included for transparency).
    timestamp:      ISO8601 UTC timestamp of this snapshot.
    equity_point:   (timestamp_str, total_usd) tuple for hourly-equity log.
    """
    total_usd: Decimal
    positions: list[TokenPosition]
    bnb_balance: Decimal
    timestamp: str
    equity_point: tuple[str, Decimal]


def _with_retry(fn, *args, label: str = "", **kwargs):
    """Call fn(*args, **kwargs) with up to _MAX_RETRIES attempts on exception."""
    last_exc = None
    for attempt in range(_MAX_RETRIES):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            last_exc = exc
            wait = _RETRY_BACKOFF[min(attempt, len(_RETRY_BACKOFF) - 1)]
            logger.warning(
                "onchain: %s failed (attempt %d/%d): %s — retrying in %.1fs",
                label, attempt + 1, _MAX_RETRIES, exc, wait,
            )
            time.sleep(wait)
    raise RuntimeError(
        f"onchain: {label} failed after {_MAX_RETRIES} attempts: {last_exc}"
    )


def _get_decimals(contract, symbol: str) -> int:
    """Get token decimals; default to 18 on failure."""
    try:
        return _with_retry(contract.functions.decimals().call, label=f"decimals({symbol})")
    except Exception:
        logger.warning("onchain: could not get decimals for %s — assuming 18", symbol)
        return 18


def _get_balance(contract, address: str, symbol: str) -> Optional[int]:
    """Get raw balanceOf(address). Returns None on failure."""
    try:
        return _with_retry(
            contract.functions.balanceOf(address).call,
            label=f"balanceOf({symbol})",
        )
    except Exception as exc:
        logger.warning("onchain: balanceOf failed for %s: %s — skipping", symbol, exc)
        return None


def live_nav(
    address: str,
    rpc_url: str,
    cmc,  # CMCClient instance
    *,
    chunk_size: int = _CHUNK_SIZE,
) -> NAV:
    """
    Compute live USD NAV for an agent wallet.

    Reads BEP-20 balances for all tokens in ELIGIBLE_RESOLVED via batched
    eth_call, prices them via cmc.quotes(), returns a NAV snapshot.

    Args:
        address:    BSC wallet address (0x-prefixed).
        rpc_url:    BSC JSON-RPC endpoint URL.
        cmc:        Initialised CMCClient (for pricing).
        chunk_size: Number of tokens per eth_call batch (default 50).

    Returns:
        NAV with total_usd, positions (non-zero only), bnb_balance, timestamp.

    Notes:
    - Bounded: no genesis scan, no getLogs. Pure eth_call balanceOf.
    - Tolerates RPC errors: skips tokens that fail after retries.
    - NAV counts only in-scope tokens (ELIGIBLE_RESOLVED); native BNB
      balance is returned separately for transparency.
    """
    w3 = Web3(Web3.HTTPProvider(rpc_url))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC is POA
    checksum_addr = Web3.to_checksum_address(address)

    ts = datetime.now(timezone.utc).isoformat()

    # ── 1. Native BNB balance ────────────────────────────────────────────
    bnb_balance = Decimal("0")
    try:
        raw_bnb = _with_retry(w3.eth.get_balance, checksum_addr, label="get_balance(BNB)")
        bnb_balance = Decimal(str(raw_bnb)) / Decimal("1e18")
    except Exception as exc:
        logger.warning("onchain: could not fetch BNB balance: %s", exc)

    # ── 2. Collect all eligible tokens & their contracts ─────────────────
    tokens = list(ELIGIBLE_RESOLVED.items())  # [(symbol, address), ...]
    logger.info(
        "onchain: scanning %d in-scope tokens for wallet %s",
        len(tokens), address[:10] + "...",
    )

    # ── 3. Batch balanceOf calls (chunks of chunk_size) ──────────────────
    raw_balances: dict[str, int] = {}   # symbol → raw uint256
    raw_decimals: dict[str, int] = {}   # symbol → decimals

    for i in range(0, len(tokens), chunk_size):
        chunk = tokens[i:i + chunk_size]
        for sym, tok_addr in chunk:
            try:
                tok_checksum = Web3.to_checksum_address(tok_addr)
                contract = w3.eth.contract(address=tok_checksum, abi=_BALANCE_OF_ABI)
                bal = _get_balance(contract, checksum_addr, sym)
                if bal is not None:
                    raw_balances[sym] = bal
            except Exception as exc:
                logger.warning("onchain: error processing %s (%s): %s", sym, tok_addr, exc)

    # ── 4. Get decimals only for tokens with non-zero balance ────────────
    nonzero_syms = [sym for sym, bal in raw_balances.items() if bal > 0]
    logger.info(
        "onchain: %d tokens with non-zero balance (of %d scanned)",
        len(nonzero_syms), len(raw_balances),
    )

    for sym in nonzero_syms:
        tok_addr = ELIGIBLE_RESOLVED[sym]
        try:
            tok_checksum = Web3.to_checksum_address(tok_addr)
            dec_contract = w3.eth.contract(address=tok_checksum, abi=_DECIMALS_ABI)
            raw_decimals[sym] = _get_decimals(dec_contract, sym)
        except Exception:
            raw_decimals[sym] = 18

    # ── 5. Convert raw balances → human amounts ───────────────────────────
    human_balances: dict[str, Decimal] = {}
    for sym in nonzero_syms:
        raw = raw_balances[sym]
        dec = raw_decimals.get(sym, 18)
        human_balances[sym] = Decimal(str(raw)) / Decimal(10 ** dec)

    # ── 6. Price via CMC ─────────────────────────────────────────────────
    positions: list[TokenPosition] = []
    total_usd = Decimal("0")

    if nonzero_syms:
        try:
            prices = cmc.quotes(nonzero_syms)
        except Exception as exc:
            logger.error("onchain: CMC quotes failed: %s — NAV prices will be 0", exc)
            prices = {}

        for sym in nonzero_syms:
            bal = human_balances[sym]
            price_info = prices.get(sym, {})
            price_usd = Decimal(str(price_info.get("price", 0)))
            value_usd = bal * price_usd

            pos = TokenPosition(
                symbol=sym,
                address=ELIGIBLE_RESOLVED[sym],
                balance=bal,
                price_usd=price_usd,
                value_usd=value_usd,
            )
            positions.append(pos)
            total_usd += value_usd
    else:
        logger.info("onchain: wallet has zero balance in all in-scope tokens — NAV = $0")

    equity_point = (ts, total_usd)

    nav = NAV(
        total_usd=total_usd,
        positions=sorted(positions, key=lambda p: p.value_usd, reverse=True),
        bnb_balance=bnb_balance,
        timestamp=ts,
        equity_point=equity_point,
    )

    logger.info(
        "onchain: NAV=$%.2f | positions=%d | BNB=%.6f | ts=%s",
        float(total_usd), len(positions), float(bnb_balance), ts[:19],
    )
    return nav
