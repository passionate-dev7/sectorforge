"""
shared/execution.py — Unified Executor interface for BSC trading agents.

Provides four execution backends selected via make_executor(mode, ...):

  paper   — TwakExecutor quote-only. No signing. Mainnet prices, no funds moved.
  fork    — Real PancakeSwap V2 swaps against a local Anvil BSC-mainnet fork.
            Anvil impersonation; no private key needed. Fork must be pre-funded.
  testnet — Real swaps on BSC testnet (chainId 97). Requires TESTNET_PRIVATE_KEY.
  live    — TwakExecutor live swap. The ONLY valid competition execution path.

All modes expose the same Executor Protocol:
    swap(sell, buy, amount, slippage) -> SwapResult
    balance(token)                    -> Decimal   (USD-pegged stables or 0x addr)
    nav()                             -> Decimal   (total USD NAV)

Import usage:
    from shared.config import load_env
    from shared.execution import make_executor

    settings = load_env()
    executor = make_executor("paper", settings)
    result   = executor.swap("USDT", "BNB", Decimal("100"))
"""
from __future__ import annotations

import logging
import os
import time
from decimal import Decimal
from typing import Optional, Protocol, runtime_checkable

from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

from .config import Settings
from .twak import SwapResult, TwakExecutor

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Key addresses
# ---------------------------------------------------------------------------

# BSC Mainnet (chainId 56)
_WBNB_MAINNET = "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c"
_USDT_MAINNET = "0x55d398326f99059fF775485246999027B3197955"
_PANCAKE_V2_ROUTER_MAINNET = "0x10ED43C718714eb63d5aA57B78B54704E256024E"
_PANCAKE_V3_ROUTER_MAINNET = "0x13f4EA83D0bd40E75C8222255bc855a974568Dd4"

# BSC Testnet (chainId 97)
_WBNB_TESTNET = "0xae13d989daC2f0dEbFf460aC112a837C89BAa7cd"
_USDT_TESTNET = "0x337610d27c682E347C9cD60BD4b3b107C9d34dDe"
_CAKE_TESTNET = "0xFa60D973F7642B748046464e165A65B7323b0C73"
_BUSD_TESTNET = "0xeD24FC36d5Ee211Ea25A80239Fb8C4Cfd80f12Ee"
_PANCAKE_V2_ROUTER_TESTNET = "0xD99D1c33F9fC3444f8101754aBC46c52416550D1"

_TESTNET_TOKENS: dict[str, str] = {
    "WBNB": _WBNB_TESTNET,
    "BNB": _WBNB_TESTNET,     # routed through WBNB
    "USDT": _USDT_TESTNET,
    "CAKE": _CAKE_TESTNET,
    "BUSD": _BUSD_TESTNET,
}

# ---------------------------------------------------------------------------
# ABIs
# ---------------------------------------------------------------------------

_PANCAKE_V2_ROUTER_ABI = [
    {
        "inputs": [
            {"internalType": "uint256", "name": "amountIn", "type": "uint256"},
            {"internalType": "uint256", "name": "amountOutMin", "type": "uint256"},
            {"internalType": "address[]", "name": "path", "type": "address[]"},
            {"internalType": "address", "name": "to", "type": "address"},
            {"internalType": "uint256", "name": "deadline", "type": "uint256"},
        ],
        "name": "swapExactTokensForTokens",
        "outputs": [{"internalType": "uint256[]", "name": "amounts", "type": "uint256[]"}],
        "stateMutability": "nonpayable",
        "type": "function",
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "amountOutMin", "type": "uint256"},
            {"internalType": "address[]", "name": "path", "type": "address[]"},
            {"internalType": "address", "name": "to", "type": "address"},
            {"internalType": "uint256", "name": "deadline", "type": "uint256"},
        ],
        "name": "swapExactETHForTokens",
        "outputs": [{"internalType": "uint256[]", "name": "amounts", "type": "uint256[]"}],
        "stateMutability": "payable",
        "type": "function",
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "amountIn", "type": "uint256"},
            {"internalType": "uint256", "name": "amountOutMin", "type": "uint256"},
            {"internalType": "address[]", "name": "path", "type": "address[]"},
            {"internalType": "address", "name": "to", "type": "address"},
            {"internalType": "uint256", "name": "deadline", "type": "uint256"},
        ],
        "name": "swapExactTokensForETH",
        "outputs": [{"internalType": "uint256[]", "name": "amounts", "type": "uint256[]"}],
        "stateMutability": "nonpayable",
        "type": "function",
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "amountIn", "type": "uint256"},
            {"internalType": "address[]", "name": "path", "type": "address[]"},
        ],
        "name": "getAmountsOut",
        "outputs": [{"internalType": "uint256[]", "name": "amounts", "type": "uint256[]"}],
        "stateMutability": "view",
        "type": "function",
    },
]

_ERC20_ABI = [
    {
        "inputs": [
            {"internalType": "address", "name": "spender", "type": "address"},
            {"internalType": "uint256", "name": "amount", "type": "uint256"},
        ],
        "name": "approve",
        "outputs": [{"internalType": "bool", "name": "", "type": "bool"}],
        "stateMutability": "nonpayable",
        "type": "function",
    },
    {
        "inputs": [{"internalType": "address", "name": "account", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "decimals",
        "outputs": [{"internalType": "uint8", "name": "", "type": "uint8"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [
            {"internalType": "address", "name": "recipient", "type": "address"},
            {"internalType": "uint256", "name": "amount", "type": "uint256"},
        ],
        "name": "transfer",
        "outputs": [{"internalType": "bool", "name": "", "type": "bool"}],
        "stateMutability": "nonpayable",
        "type": "function",
    },
]

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ExecutorUnavailableError(Exception):
    """Raised when an executor backend cannot be used (missing config/process)."""


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class Executor(Protocol):
    """Unified execution interface for all BSC trading backends."""

    def swap(
        self,
        sell: str,
        buy: str,
        amount: Decimal,
        slippage: float = 1.0,
    ) -> SwapResult:
        """
        Execute or simulate a swap.

        Args:
            sell:     Symbol of the token to sell (e.g. "USDT") or 0x address.
            buy:      Symbol of the token to buy  (e.g. "BNB")  or 0x address.
            amount:   Amount of *sell* token to swap.
            slippage: Max acceptable slippage in percent (default 1.0 = 1%).

        Returns:
            SwapResult. dry_run=True means no funds moved.
        """
        ...

    def balance(self, token: str) -> Decimal:
        """
        Return wallet balance of a token.

        Args:
            token: Symbol (e.g. "BNB", "USDT") or 0x contract address.

        Returns:
            Human-readable Decimal balance (decimals-adjusted). Returns
            Decimal("0") if the token is unknown or balance is unavailable.
        """
        ...

    def nav(self) -> Decimal:
        """
        Return total USD-denominated Net Asset Value of the wallet.

        Returns:
            Decimal USD value. Returns Decimal("0") on error.
        """
        ...


# ---------------------------------------------------------------------------
# Helpers shared across fork / testnet backends
# ---------------------------------------------------------------------------


def _w3_connect(rpc_url: str) -> Web3:
    """Create a Web3 instance with POA middleware (needed for BSC)."""
    w3 = Web3(Web3.HTTPProvider(rpc_url))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
    return w3


def _resolve_token_address(
    symbol_or_addr: str,
    wbnb: str,
    usdt: str,
    extra: Optional[dict[str, str]] = None,
) -> Optional[str]:
    """
    Resolve a token symbol or 0x address to a checksummed ERC-20 address.

    BNB is treated as the native token sentinel (returned as-is when caller
    needs to distinguish it). WBNB returns the WBNB contract address.
    Returns None if symbol is unrecognised and not a 0x address.
    """
    sym = symbol_or_addr.upper()
    fixed = {
        "WBNB": wbnb,
        "USDT": usdt,
    }
    if extra:
        fixed.update({k.upper(): v for k, v in extra.items()})

    if sym in fixed:
        return Web3.to_checksum_address(fixed[sym])

    # Raw 0x address
    if symbol_or_addr.startswith("0x") and len(symbol_or_addr) == 42:
        return Web3.to_checksum_address(symbol_or_addr)

    return None


def _erc20_balance(w3: Web3, token_addr: str, wallet: str) -> Decimal:
    """Read ERC-20 balanceOf, adjusted for decimals."""
    contract = w3.eth.contract(
        address=Web3.to_checksum_address(token_addr),
        abi=_ERC20_ABI,
    )
    try:
        decimals: int = contract.functions.decimals().call()
    except Exception:
        decimals = 18
    raw: int = contract.functions.balanceOf(Web3.to_checksum_address(wallet)).call()
    return Decimal(str(raw)) / Decimal(10 ** decimals)


def _bnb_price_from_pancake(w3: Web3, router_addr: str, wbnb: str, usdt: str) -> Decimal:
    """
    Get BNB/USD price via PancakeSwap V2 getAmountsOut (1 WBNB → USDT path).
    Falls back to Decimal("0") on any error.
    """
    try:
        router = w3.eth.contract(
            address=Web3.to_checksum_address(router_addr),
            abi=_PANCAKE_V2_ROUTER_ABI,
        )
        one_bnb = 10 ** 18
        amounts = router.functions.getAmountsOut(
            one_bnb,
            [Web3.to_checksum_address(wbnb), Web3.to_checksum_address(usdt)],
        ).call()
        # USDT is 18 decimals on BSC
        return Decimal(str(amounts[1])) / Decimal(10 ** 18)
    except Exception as exc:
        logger.warning("_bnb_price_from_pancake: %s", exc)
        return Decimal("0")


def _parse_portfolio_balance(portfolio: dict, symbol: str) -> Decimal:
    """
    Parse a token balance from TwakExecutor.portfolio() response.

    TWAK portfolio() returns something like:
      {"balances": [{"symbol": "BNB", "balance": "1.23", ...}, ...]}
    or
      {"tokens": [{"symbol": "USDT", "amount": "500.00", ...}, ...]}
    """
    # Try "balances" key first
    for entry in portfolio.get("balances", []):
        sym = (entry.get("symbol") or "").upper()
        if sym == symbol.upper():
            val = entry.get("balance") or entry.get("amount") or entry.get("value") or "0"
            try:
                return Decimal(str(val))
            except Exception:
                return Decimal("0")

    # Try "tokens" key
    for entry in portfolio.get("tokens", []):
        sym = (entry.get("symbol") or "").upper()
        if sym == symbol.upper():
            val = entry.get("amount") or entry.get("balance") or "0"
            try:
                return Decimal(str(val))
            except Exception:
                return Decimal("0")

    return Decimal("0")


def _sum_portfolio_usd(portfolio: dict) -> Decimal:
    """
    Sum all USD values from a TwakExecutor.portfolio() response.

    Handles both:
      {"total_usd": "1234.56"}
      {"balances": [{"usd_value": "...", ...}]}
    """
    # Top-level total
    for key in ("total_usd", "totalUsd", "total", "usdTotal"):
        if key in portfolio and portfolio[key] is not None:
            try:
                return Decimal(str(portfolio[key]))
            except Exception:
                pass

    # Sum per-entry USD values
    total = Decimal("0")
    for entry in portfolio.get("balances", []) + portfolio.get("tokens", []):
        for vkey in ("usd_value", "usdValue", "valueUsd", "value_usd", "usd"):
            if vkey in entry:
                try:
                    total += Decimal(str(entry[vkey]))
                except Exception:
                    pass
                break
    return total


# ---------------------------------------------------------------------------
# PaperExecutor
# ---------------------------------------------------------------------------


class PaperExecutor:
    """
    Quote-only executor using TwakExecutor on BSC mainnet.

    Calls twak swap --quote-only for every swap(). No funds ever move.
    Balance / NAV reads from twak portfolio. Falls back to Decimal("0") on
    any TWAK error (e.g. wallet not configured, API rate limit).
    """

    def __init__(self, settings: Settings, profile: Optional[str] = None) -> None:
        self._twak = TwakExecutor(settings, profile=profile)
        self._portfolio_cache: Optional[dict] = None
        self._portfolio_ts: float = 0.0
        self._portfolio_ttl: float = 30.0  # seconds

    def _get_portfolio(self) -> dict:
        """Fetch portfolio with a 30s TTL cache to avoid hammering TWAK."""
        now = time.monotonic()
        if self._portfolio_cache is None or (now - self._portfolio_ts) > self._portfolio_ttl:
            try:
                self._portfolio_cache = self._twak.portfolio()
                self._portfolio_ts = now
            except Exception as exc:
                logger.warning("PaperExecutor.portfolio() error: %s", exc)
                self._portfolio_cache = {}
        return self._portfolio_cache or {}

    def swap(
        self,
        sell: str,
        buy: str,
        amount: Decimal,
        slippage: float = 1.0,
    ) -> SwapResult:
        """
        Return a paper SwapResult based on a live mainnet quote.

        No funds move. Uses TwakExecutor.quote() (--quote-only).
        On any TWAK error, returns a zero-output SwapResult with dry_run=True.
        """
        try:
            quote = self._twak.quote(sell, buy, amount, slippage)
            logger.info(
                "[PAPER] %s %s → %s %s (provider=%s)",
                amount, sell.upper(), quote.buy_amount, buy.upper(), quote.provider,
            )
            return SwapResult(
                tx_hash=None,
                sell_symbol=quote.sell_symbol,
                buy_symbol=quote.buy_symbol,
                sell_amount=quote.sell_amount,
                buy_amount=quote.buy_amount,
                provider=quote.provider,
                chain=quote.chain,
                dry_run=True,
                raw=quote.raw,
            )
        except Exception as exc:
            logger.warning("PaperExecutor.swap() error: %s — returning zero result", exc)
            return SwapResult(
                tx_hash=None,
                sell_symbol=sell.upper(),
                buy_symbol=buy.upper(),
                sell_amount=amount,
                buy_amount=Decimal("0"),
                provider="paper-fallback",
                chain="bsc",
                dry_run=True,
                raw={"error": str(exc)},
            )

    def balance(self, token: str) -> Decimal:
        """
        Return wallet balance for a token from TWAK portfolio.

        Falls back to Decimal("0") if portfolio is unavailable.
        """
        portfolio = self._get_portfolio()
        sym = token.upper()
        # Also accept 0x addresses: skip symbol lookup for those
        if token.startswith("0x"):
            logger.warning(
                "PaperExecutor.balance(): 0x address %s — TWAK portfolio uses symbols; returning 0",
                token,
            )
            return Decimal("0")
        return _parse_portfolio_balance(portfolio, sym)

    def nav(self) -> Decimal:
        """
        Return total USD NAV from TWAK portfolio.

        Falls back to Decimal("0") on error.
        """
        portfolio = self._get_portfolio()
        return _sum_portfolio_usd(portfolio)


# ---------------------------------------------------------------------------
# ForkExecutor
# ---------------------------------------------------------------------------


class ForkExecutor:
    """
    Real PancakeSwap V2 swaps against a local Anvil BSC-mainnet fork.

    Anvil must be running at fork_rpc (default http://127.0.0.1:8546) with
    BSC mainnet forked. The agent wallet must have been pre-funded via
    fork-fund.sh (or equivalent) before using this executor.

    Uses anvil_impersonateAccount so NO private key is required.
    """

    def __init__(
        self,
        settings: Settings,
        fork_rpc: str = "http://127.0.0.1:8546",
    ) -> None:
        self._settings = settings
        self._fork_rpc = fork_rpc
        self._wallet = settings.agent_wallet_address

        if not self._wallet:
            raise ExecutorUnavailableError(
                "fork: AGENT_WALLET_ADDRESS not set in Settings. "
                "Set AGENT_WALLET_ADDRESS in build/.env."
            )

        # Connect and verify anvil is alive
        self._w3 = _w3_connect(fork_rpc)
        if not self._w3.is_connected():
            raise ExecutorUnavailableError(
                f"fork: anvil not running at {fork_rpc}. "
                "Start it with: anvil --fork-url <BSC_RPC> --port 8546"
            )

        chain_id = self._w3.eth.chain_id
        logger.info(
            "ForkExecutor: connected to anvil at %s (chainId=%d)", fork_rpc, chain_id
        )

        self._router_addr = Web3.to_checksum_address(_PANCAKE_V2_ROUTER_MAINNET)
        self._router = self._w3.eth.contract(
            address=self._router_addr,
            abi=_PANCAKE_V2_ROUTER_ABI,
        )

        # Impersonate wallet on anvil once at init
        self._impersonate()

    def _impersonate(self) -> None:
        """Tell anvil to impersonate the agent wallet (auto-signs txs)."""
        self._w3.provider.make_request(  # type: ignore[union-attr]
            "anvil_impersonateAccount", [self._wallet]
        )
        logger.info("ForkExecutor: impersonating %s on anvil", self._wallet[:12] + "...")

    def _resolve_address(self, symbol_or_addr: str) -> Optional[str]:
        return _resolve_token_address(
            symbol_or_addr,
            wbnb=_WBNB_MAINNET,
            usdt=_USDT_MAINNET,
        )

    def _get_decimals(self, token_addr: str) -> int:
        try:
            contract = self._w3.eth.contract(
                address=Web3.to_checksum_address(token_addr),
                abi=_ERC20_ABI,
            )
            return contract.functions.decimals().call()
        except Exception:
            return 18

    def _approve_token(self, token_addr: str, amount_raw: int) -> None:
        """
        Approve PancakeSwap V2 Router to spend sell token.
        Uses anvil impersonation — no signing key needed.
        """
        contract = self._w3.eth.contract(
            address=Web3.to_checksum_address(token_addr),
            abi=_ERC20_ABI,
        )
        approve_data = contract.encodeABI(
            fn_name="approve",
            args=[self._router_addr, amount_raw],
        )
        tx = {
            "from": self._wallet,
            "to": Web3.to_checksum_address(token_addr),
            "data": approve_data,
            "gas": 100_000,
        }
        tx_hash = self._w3.eth.send_transaction(tx)
        receipt = self._w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)
        if receipt.status != 1:
            raise RuntimeError(f"fork: approve() failed for {token_addr}")
        logger.debug("ForkExecutor: approved router for %s (raw=%d)", token_addr, amount_raw)

    def _get_amounts_out(self, amount_raw: int, path: list[str]) -> list[int]:
        """Call getAmountsOut to get expected output amounts along path."""
        return self._router.functions.getAmountsOut(amount_raw, path).call()

    def swap(
        self,
        sell: str,
        buy: str,
        amount: Decimal,
        slippage: float = 1.0,
    ) -> SwapResult:
        """
        Execute a real PancakeSwap V2 swap on the Anvil fork.

        Handles three cases:
          - Token → Token  (swapExactTokensForTokens)
          - BNB   → Token  (swapExactETHForTokens)
          - Token → BNB    (swapExactTokensForETH)

        Args:
            sell:     Token symbol or 0x address to sell.
            buy:      Token symbol or 0x address to buy.
            amount:   Human-readable amount of sell token.
            slippage: Max slippage in percent.

        Returns:
            SwapResult with dry_run=False and real tx_hash.
        """
        sell_sym = sell.upper()
        buy_sym = buy.upper()
        is_sell_native = sell_sym in ("BNB",)
        is_buy_native = buy_sym in ("BNB",)

        # Resolve addresses
        sell_addr = self._resolve_address(sell)
        buy_addr = self._resolve_address(buy)

        if sell_addr is None or buy_addr is None:
            raise ValueError(
                f"ForkExecutor.swap: unrecognised token symbol. "
                f"sell={sell!r} → {sell_addr}, buy={buy!r} → {buy_addr}. "
                "Pass 0x addresses or extend _resolve_address()."
            )

        deadline = self._w3.eth.get_block("latest")["timestamp"] + 300  # 5 min

        if is_sell_native:
            # BNB → Token: swapExactETHForTokens
            sell_decimals = 18
            amount_raw = int(amount * Decimal(10 ** sell_decimals))
            path = [
                Web3.to_checksum_address(_WBNB_MAINNET),
                Web3.to_checksum_address(buy_addr),
            ]
            amounts_out = self._get_amounts_out(amount_raw, path)
            min_out = int(amounts_out[-1] * (1 - slippage / 100))

            swap_data = self._router.encodeABI(
                fn_name="swapExactETHForTokens",
                args=[min_out, path, self._wallet, deadline],
            )
            tx = {
                "from": self._wallet,
                "to": self._router_addr,
                "data": swap_data,
                "value": amount_raw,
                "gas": 300_000,
            }
            tx_hash = self._w3.eth.send_transaction(tx)
        elif is_buy_native:
            # Token → BNB: swapExactTokensForETH
            sell_decimals = self._get_decimals(sell_addr)
            amount_raw = int(amount * Decimal(10 ** sell_decimals))
            path = [
                Web3.to_checksum_address(sell_addr),
                Web3.to_checksum_address(_WBNB_MAINNET),
            ]
            amounts_out = self._get_amounts_out(amount_raw, path)
            min_out = int(amounts_out[-1] * (1 - slippage / 100))

            self._approve_token(sell_addr, amount_raw)

            swap_data = self._router.encodeABI(
                fn_name="swapExactTokensForETH",
                args=[amount_raw, min_out, path, self._wallet, deadline],
            )
            tx = {
                "from": self._wallet,
                "to": self._router_addr,
                "data": swap_data,
                "gas": 300_000,
            }
            tx_hash = self._w3.eth.send_transaction(tx)
        else:
            # Token → Token: swapExactTokensForTokens
            sell_decimals = self._get_decimals(sell_addr)
            amount_raw = int(amount * Decimal(10 ** sell_decimals))
            path = [
                Web3.to_checksum_address(sell_addr),
                Web3.to_checksum_address(buy_addr),
            ]
            # Try direct path first; if no pair, route via WBNB
            try:
                amounts_out = self._get_amounts_out(amount_raw, path)
            except Exception:
                path = [
                    Web3.to_checksum_address(sell_addr),
                    Web3.to_checksum_address(_WBNB_MAINNET),
                    Web3.to_checksum_address(buy_addr),
                ]
                amounts_out = self._get_amounts_out(amount_raw, path)

            min_out = int(amounts_out[-1] * (1 - slippage / 100))

            self._approve_token(sell_addr, amount_raw)

            swap_data = self._router.encodeABI(
                fn_name="swapExactTokensForTokens",
                args=[amount_raw, min_out, path, self._wallet, deadline],
            )
            tx = {
                "from": self._wallet,
                "to": self._router_addr,
                "data": swap_data,
                "gas": 300_000,
            }
            tx_hash = self._w3.eth.send_transaction(tx)

        receipt = self._w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
        if receipt.status != 1:
            raise RuntimeError(
                f"ForkExecutor.swap: tx reverted. hash={tx_hash.hex()}"
            )

        buy_decimals = 18 if is_buy_native else self._get_decimals(buy_addr)
        buy_amount = Decimal(str(amounts_out[-1])) / Decimal(10 ** buy_decimals)

        logger.info(
            "[FORK] swapped %s %s → %s %s | tx=%s",
            amount, sell_sym, buy_amount, buy_sym, tx_hash.hex()[:20] + "...",
        )
        return SwapResult(
            tx_hash=tx_hash.hex(),
            sell_symbol=sell_sym,
            buy_symbol=buy_sym,
            sell_amount=amount,
            buy_amount=buy_amount,
            provider="pancakeswap-v2-fork",
            chain="bsc-fork",
            dry_run=False,
            raw={"receipt_status": receipt.status, "tx_hash": tx_hash.hex()},
        )

    def balance(self, token: str) -> Decimal:
        """
        Return token balance of the agent wallet on the anvil fork.

        For "BNB" / "WBNB" returns native ETH balance (BNB on the fork).
        For other symbols / 0x addresses reads ERC-20 balanceOf.
        """
        sym = token.upper()
        if sym in ("BNB", "WBNB"):
            raw = self._w3.eth.get_balance(Web3.to_checksum_address(self._wallet))
            return Decimal(str(raw)) / Decimal(10 ** 18)

        addr = self._resolve_address(token)
        if addr is None:
            logger.warning("ForkExecutor.balance: unrecognised token %r — returning 0", token)
            return Decimal("0")

        return _erc20_balance(self._w3, addr, self._wallet)

    def nav(self) -> Decimal:
        """
        Total USD NAV on the fork.

        USDT balance + BNB balance * BNB/USDT price (from PancakeSwap getAmountsOut).
        """
        usdt_bal = self.balance("USDT")
        bnb_bal = self.balance("BNB")
        bnb_price = _bnb_price_from_pancake(
            self._w3,
            _PANCAKE_V2_ROUTER_MAINNET,
            _WBNB_MAINNET,
            _USDT_MAINNET,
        )
        return usdt_bal + (bnb_bal * bnb_price)


# ---------------------------------------------------------------------------
# TenderlyExecutor — fork backend using Tenderly Virtual TestNet cheat RPCs
# ---------------------------------------------------------------------------


def _is_tenderly_rpc(rpc_url: str) -> bool:
    """Return True if the RPC URL looks like a Tenderly Virtual TestNet endpoint."""
    return "tenderly" in rpc_url.lower() or "gateway.tenderly.co" in rpc_url.lower()


class TenderlyExecutor:
    """
    Real PancakeSwap V2 swaps against a Tenderly Virtual TestNet fork of BSC mainnet.

    The Tenderly Virtual TestNet exposes admin cheat-RPCs for funding, which are
    more reliable than whale impersonation:
      - tenderly_setBalance(address, hexWei)          — set native BNB balance
      - tenderly_setErc20Balance(token, address, hexAmount) — set ERC-20 balance

    Uses anvil_impersonateAccount (also supported by Tenderly) for transaction
    signing, so no private key is required.

    Set TENDERLY_RPC_URL in build/.env to a Tenderly Virtual TestNet admin RPC URL.
    If absent, all calls raise ExecutorUnavailableError.
    """

    def __init__(
        self,
        settings: Settings,
        tenderly_rpc: str,
    ) -> None:
        self._settings = settings
        self._tenderly_rpc = tenderly_rpc
        self._wallet = settings.agent_wallet_address

        if not self._wallet:
            raise ExecutorUnavailableError(
                "tenderly: AGENT_WALLET_ADDRESS not set in Settings. "
                "Set AGENT_WALLET_ADDRESS in build/.env."
            )

        self._w3 = _w3_connect(tenderly_rpc)
        if not self._w3.is_connected():
            raise ExecutorUnavailableError(
                f"tenderly: cannot connect to Tenderly Virtual TestNet at {tenderly_rpc}. "
                "Check TENDERLY_RPC_URL in build/.env."
            )

        chain_id = self._w3.eth.chain_id
        logger.info(
            "TenderlyExecutor: connected to %s (chainId=%d)", tenderly_rpc, chain_id
        )

        self._router_addr = Web3.to_checksum_address(_PANCAKE_V2_ROUTER_MAINNET)
        self._router = self._w3.eth.contract(
            address=self._router_addr,
            abi=_PANCAKE_V2_ROUTER_ABI,
        )

        # Impersonate wallet so we can send txs without a private key
        self._impersonate()

    def _impersonate(self) -> None:
        """Tell Tenderly to impersonate the agent wallet."""
        self._w3.provider.make_request(  # type: ignore[union-attr]
            "anvil_impersonateAccount", [self._wallet]
        )
        logger.info("TenderlyExecutor: impersonating %s", self._wallet[:12] + "...")

    def fund_gas(self, amount_bnb: Decimal = Decimal("1")) -> None:
        """
        Set native BNB balance via Tenderly cheat RPC.

        Uses tenderly_setBalance(address, hexWei).
        """
        amount_wei = int(amount_bnb * Decimal(10 ** 18))
        hex_wei = hex(amount_wei)
        result = self._w3.provider.make_request(  # type: ignore[union-attr]
            "tenderly_setBalance", [self._wallet, hex_wei]
        )
        logger.info(
            "TenderlyExecutor.fund_gas: set %s BNB for %s (result=%s)",
            amount_bnb, self._wallet[:12] + "...", result,
        )

    def fund_token(self, token_addr: str, amount_human: Decimal) -> None:
        """
        Set ERC-20 token balance via Tenderly cheat RPC.

        Primary method: tenderly_setErc20Balance(token, address, hexAmount)
        Fallback:       tenderly_addErc20Balance(token, address, hexAmount)
        # CONFIRM: Tenderly docs list tenderly_setErc20Balance as the canonical name
        # for Virtual TestNet admin RPCs. tenderly_addErc20Balance is an alias on some
        # versions. If both fail, the method falls through to an error.
        """
        contract = self._w3.eth.contract(
            address=Web3.to_checksum_address(token_addr),
            abi=_ERC20_ABI,
        )
        try:
            decimals: int = contract.functions.decimals().call()
        except Exception:
            decimals = 18
        amount_raw = int(amount_human * Decimal(10 ** decimals))
        hex_amount = hex(amount_raw)
        checksum_addr = Web3.to_checksum_address(token_addr)
        checksum_wallet = Web3.to_checksum_address(self._wallet)

        # Try primary method first
        try:
            result = self._w3.provider.make_request(  # type: ignore[union-attr]
                "tenderly_setErc20Balance",
                [checksum_addr, checksum_wallet, hex_amount],
            )
            if result.get("error"):
                raise RuntimeError(result["error"])
            logger.info(
                "TenderlyExecutor.fund_token: set %s tokens (%s) for %s via tenderly_setErc20Balance",
                amount_human, token_addr[:12] + "...", self._wallet[:12] + "...",
            )
            return
        except Exception as exc:
            logger.debug("tenderly_setErc20Balance failed (%s), trying fallback", exc)

        # Fallback: tenderly_addErc20Balance
        # # CONFIRM: verify method name against Tenderly Virtual TestNet docs
        result = self._w3.provider.make_request(  # type: ignore[union-attr]
            "tenderly_addErc20Balance",
            [checksum_addr, checksum_wallet, hex_amount],
        )
        if result.get("error"):
            raise RuntimeError(
                f"TenderlyExecutor.fund_token: both tenderly_setErc20Balance and "
                f"tenderly_addErc20Balance failed for {token_addr}: {result['error']}"
            )
        logger.info(
            "TenderlyExecutor.fund_token: set %s tokens (%s) for %s via tenderly_addErc20Balance",
            amount_human, token_addr[:12] + "...", self._wallet[:12] + "...",
        )

    def _resolve_address(self, symbol_or_addr: str) -> Optional[str]:
        return _resolve_token_address(
            symbol_or_addr,
            wbnb=_WBNB_MAINNET,
            usdt=_USDT_MAINNET,
        )

    def _get_decimals(self, token_addr: str) -> int:
        try:
            contract = self._w3.eth.contract(
                address=Web3.to_checksum_address(token_addr),
                abi=_ERC20_ABI,
            )
            return contract.functions.decimals().call()
        except Exception:
            return 18

    def _approve_token(self, token_addr: str, amount_raw: int) -> None:
        """Approve PancakeSwap V2 Router via Tenderly impersonation."""
        contract = self._w3.eth.contract(
            address=Web3.to_checksum_address(token_addr),
            abi=_ERC20_ABI,
        )
        approve_data = contract.encodeABI(
            fn_name="approve",
            args=[self._router_addr, amount_raw],
        )
        tx = {
            "from": self._wallet,
            "to": Web3.to_checksum_address(token_addr),
            "data": approve_data,
            "gas": 100_000,
        }
        tx_hash = self._w3.eth.send_transaction(tx)
        receipt = self._w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)
        if receipt.status != 1:
            raise RuntimeError(f"tenderly: approve() failed for {token_addr}")
        logger.debug("TenderlyExecutor: approved router for %s (raw=%d)", token_addr, amount_raw)

    def _get_amounts_out(self, amount_raw: int, path: list[str]) -> list[int]:
        return self._router.functions.getAmountsOut(amount_raw, path).call()

    def swap(
        self,
        sell: str,
        buy: str,
        amount: Decimal,
        slippage: float = 1.0,
    ) -> SwapResult:
        """
        Execute a real PancakeSwap V2 swap on the Tenderly Virtual TestNet fork.

        Identical swap logic to ForkExecutor — same token resolution, same router
        calls — but funded via Tenderly cheat RPCs instead of whale impersonation.
        """
        sell_sym = sell.upper()
        buy_sym = buy.upper()
        is_sell_native = sell_sym in ("BNB",)
        is_buy_native = buy_sym in ("BNB",)

        sell_addr = self._resolve_address(sell)
        buy_addr = self._resolve_address(buy)

        if sell_addr is None or buy_addr is None:
            raise ValueError(
                f"TenderlyExecutor.swap: unrecognised token symbol. "
                f"sell={sell!r} → {sell_addr}, buy={buy!r} → {buy_addr}. "
                "Pass 0x addresses or extend _resolve_address()."
            )

        deadline = self._w3.eth.get_block("latest")["timestamp"] + 300

        if is_sell_native:
            sell_decimals = 18
            amount_raw = int(amount * Decimal(10 ** sell_decimals))
            path = [
                Web3.to_checksum_address(_WBNB_MAINNET),
                Web3.to_checksum_address(buy_addr),
            ]
            amounts_out = self._get_amounts_out(amount_raw, path)
            min_out = int(amounts_out[-1] * (1 - slippage / 100))
            swap_data = self._router.encodeABI(
                fn_name="swapExactETHForTokens",
                args=[min_out, path, self._wallet, deadline],
            )
            tx = {
                "from": self._wallet,
                "to": self._router_addr,
                "data": swap_data,
                "value": amount_raw,
                "gas": 300_000,
            }
            tx_hash = self._w3.eth.send_transaction(tx)
        elif is_buy_native:
            sell_decimals = self._get_decimals(sell_addr)
            amount_raw = int(amount * Decimal(10 ** sell_decimals))
            path = [
                Web3.to_checksum_address(sell_addr),
                Web3.to_checksum_address(_WBNB_MAINNET),
            ]
            amounts_out = self._get_amounts_out(amount_raw, path)
            min_out = int(amounts_out[-1] * (1 - slippage / 100))
            self._approve_token(sell_addr, amount_raw)
            swap_data = self._router.encodeABI(
                fn_name="swapExactTokensForETH",
                args=[amount_raw, min_out, path, self._wallet, deadline],
            )
            tx = {
                "from": self._wallet,
                "to": self._router_addr,
                "data": swap_data,
                "gas": 300_000,
            }
            tx_hash = self._w3.eth.send_transaction(tx)
        else:
            sell_decimals = self._get_decimals(sell_addr)
            amount_raw = int(amount * Decimal(10 ** sell_decimals))
            path = [
                Web3.to_checksum_address(sell_addr),
                Web3.to_checksum_address(buy_addr),
            ]
            try:
                amounts_out = self._get_amounts_out(amount_raw, path)
            except Exception:
                path = [
                    Web3.to_checksum_address(sell_addr),
                    Web3.to_checksum_address(_WBNB_MAINNET),
                    Web3.to_checksum_address(buy_addr),
                ]
                amounts_out = self._get_amounts_out(amount_raw, path)
            min_out = int(amounts_out[-1] * (1 - slippage / 100))
            self._approve_token(sell_addr, amount_raw)
            swap_data = self._router.encodeABI(
                fn_name="swapExactTokensForTokens",
                args=[amount_raw, min_out, path, self._wallet, deadline],
            )
            tx = {
                "from": self._wallet,
                "to": self._router_addr,
                "data": swap_data,
                "gas": 300_000,
            }
            tx_hash = self._w3.eth.send_transaction(tx)

        receipt = self._w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
        if receipt.status != 1:
            raise RuntimeError(
                f"TenderlyExecutor.swap: tx reverted. hash={tx_hash.hex()}"
            )

        buy_decimals = 18 if is_buy_native else self._get_decimals(buy_addr)
        buy_amount = Decimal(str(amounts_out[-1])) / Decimal(10 ** buy_decimals)

        logger.info(
            "[TENDERLY] swapped %s %s → %s %s | tx=%s",
            amount, sell_sym, buy_amount, buy_sym, tx_hash.hex()[:20] + "...",
        )
        return SwapResult(
            tx_hash=tx_hash.hex(),
            sell_symbol=sell_sym,
            buy_symbol=buy_sym,
            sell_amount=amount,
            buy_amount=buy_amount,
            provider="pancakeswap-v2-tenderly",
            chain="bsc-tenderly",
            dry_run=False,
            raw={"receipt_status": receipt.status, "tx_hash": tx_hash.hex()},
        )

    def balance(self, token: str) -> Decimal:
        """Return token balance of the agent wallet on the Tenderly Virtual TestNet."""
        sym = token.upper()
        if sym in ("BNB", "WBNB"):
            raw = self._w3.eth.get_balance(Web3.to_checksum_address(self._wallet))
            return Decimal(str(raw)) / Decimal(10 ** 18)

        addr = self._resolve_address(token)
        if addr is None:
            logger.warning("TenderlyExecutor.balance: unrecognised token %r — returning 0", token)
            return Decimal("0")

        return _erc20_balance(self._w3, addr, self._wallet)

    def nav(self) -> Decimal:
        """Total USD NAV on the Tenderly Virtual TestNet."""
        usdt_bal = self.balance("USDT")
        bnb_bal = self.balance("BNB")
        bnb_price = _bnb_price_from_pancake(
            self._w3,
            _PANCAKE_V2_ROUTER_MAINNET,
            _WBNB_MAINNET,
            _USDT_MAINNET,
        )
        return usdt_bal + (bnb_bal * bnb_price)


# ---------------------------------------------------------------------------
# BSCTestnetExecutor (name avoids pytest collection warning on "Test*" prefix)
# ---------------------------------------------------------------------------


class TestnetExecutor:
    """
    Real PancakeSwap V2 swaps on BSC testnet (chainId 97).

    Requires TESTNET_PRIVATE_KEY in the process environment (a throwaway
    dev key — never use a mainnet key here). If absent, all methods raise
    ExecutorUnavailableError.

    Only tokens known to be deployed on BSC testnet are supported:
      WBNB, BNB, USDT, CAKE, BUSD
    Unsupported tokens return a dry_run=True SwapResult with raw["error"].
    """

    _BSC_TESTNET_RPC = "https://data-seed-prebsc-1-s1.binance.org:8545"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        pk = os.environ.get("TESTNET_PRIVATE_KEY")
        if not pk:
            self.available = False
            logger.warning(
                "TestnetExecutor: TESTNET_PRIVATE_KEY not set — all calls will raise"
            )
            return
        self.available = True

        rpc = os.environ.get("BSC_TESTNET_RPC_URL", self._BSC_TESTNET_RPC)
        self._w3 = _w3_connect(rpc)
        if not self._w3.is_connected():
            self.available = False
            logger.warning("TestnetExecutor: cannot connect to BSC testnet at %s", rpc)
            return

        chain_id = self._w3.eth.chain_id
        if chain_id != 97:
            raise ExecutorUnavailableError(
                f"TestnetExecutor: expected chainId=97, got {chain_id}. "
                "Check BSC_TESTNET_RPC_URL."
            )

        self._account = self._w3.eth.account.from_key(pk)
        self._wallet = self._account.address
        logger.info(
            "TestnetExecutor: wallet=%s on BSC testnet (chainId=97)",
            self._wallet[:12] + "...",
        )

        self._router_addr = Web3.to_checksum_address(_PANCAKE_V2_ROUTER_TESTNET)
        self._router = self._w3.eth.contract(
            address=self._router_addr,
            abi=_PANCAKE_V2_ROUTER_ABI,
        )

    def _require_available(self) -> None:
        if not self.available:
            raise ExecutorUnavailableError(
                "testnet: TESTNET_PRIVATE_KEY not set in environment. "
                "Export TESTNET_PRIVATE_KEY=<your-throwaway-dev-key> before using TestnetExecutor."
            )

    def _resolve_address(self, symbol_or_addr: str) -> Optional[str]:
        sym = symbol_or_addr.upper()
        if sym in _TESTNET_TOKENS:
            return Web3.to_checksum_address(_TESTNET_TOKENS[sym])
        if symbol_or_addr.startswith("0x") and len(symbol_or_addr) == 42:
            return Web3.to_checksum_address(symbol_or_addr)
        return None

    def _get_decimals(self, token_addr: str) -> int:
        try:
            contract = self._w3.eth.contract(
                address=Web3.to_checksum_address(token_addr),
                abi=_ERC20_ABI,
            )
            return contract.functions.decimals().call()
        except Exception:
            return 18

    def _approve_and_sign(self, token_addr: str, amount_raw: int) -> None:
        """ERC-20 approve via local-signed transaction."""
        contract = self._w3.eth.contract(
            address=Web3.to_checksum_address(token_addr),
            abi=_ERC20_ABI,
        )
        nonce = self._w3.eth.get_transaction_count(self._wallet)
        tx = contract.functions.approve(self._router_addr, amount_raw).build_transaction({
            "from": self._wallet,
            "nonce": nonce,
            "gas": 100_000,
            "gasPrice": self._w3.eth.gas_price,
            "chainId": 97,
        })
        signed = self._account.sign_transaction(tx)
        tx_hash = self._w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = self._w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)
        if receipt.status != 1:
            raise RuntimeError(f"testnet: approve() failed for {token_addr}")

    def swap(
        self,
        sell: str,
        buy: str,
        amount: Decimal,
        slippage: float = 1.0,
    ) -> SwapResult:
        """
        Execute a real swap on BSC testnet via PancakeSwap testnet router.

        If either token is not available on testnet, returns a dry_run=True
        SwapResult with raw["error"] explaining which token is missing.
        """
        self._require_available()

        sell_sym = sell.upper()
        buy_sym = buy.upper()

        sell_addr = self._resolve_address(sell)
        buy_addr = self._resolve_address(buy)

        if sell_addr is None or buy_addr is None:
            missing = []
            if sell_addr is None:
                missing.append(sell_sym)
            if buy_addr is None:
                missing.append(buy_sym)
            msg = f"token(s) not on testnet: {', '.join(missing)}"
            logger.warning("TestnetExecutor.swap: %s", msg)
            return SwapResult(
                tx_hash=None,
                sell_symbol=sell_sym,
                buy_symbol=buy_sym,
                sell_amount=amount,
                buy_amount=Decimal("0"),
                provider="testnet-unavailable",
                chain="bsc-testnet",
                dry_run=True,
                raw={"error": msg},
            )

        is_sell_native = sell_sym in ("BNB",)
        is_buy_native = buy_sym in ("BNB",)
        deadline = self._w3.eth.get_block("latest")["timestamp"] + 300

        nonce = self._w3.eth.get_transaction_count(self._wallet)

        if is_sell_native:
            # BNB → Token
            amount_raw = int(amount * Decimal(10 ** 18))
            path = [
                Web3.to_checksum_address(_WBNB_TESTNET),
                Web3.to_checksum_address(buy_addr),
            ]
            amounts_out = self._router.functions.getAmountsOut(amount_raw, path).call()
            min_out = int(amounts_out[-1] * (1 - slippage / 100))
            tx = self._router.functions.swapExactETHForTokens(
                min_out, path, self._wallet, deadline
            ).build_transaction({
                "from": self._wallet,
                "value": amount_raw,
                "nonce": nonce,
                "gas": 300_000,
                "gasPrice": self._w3.eth.gas_price,
                "chainId": 97,
            })
        elif is_buy_native:
            # Token → BNB
            sell_decimals = self._get_decimals(sell_addr)
            amount_raw = int(amount * Decimal(10 ** sell_decimals))
            self._approve_and_sign(sell_addr, amount_raw)
            nonce = self._w3.eth.get_transaction_count(self._wallet)

            path = [
                Web3.to_checksum_address(sell_addr),
                Web3.to_checksum_address(_WBNB_TESTNET),
            ]
            amounts_out = self._router.functions.getAmountsOut(amount_raw, path).call()
            min_out = int(amounts_out[-1] * (1 - slippage / 100))
            tx = self._router.functions.swapExactTokensForETH(
                amount_raw, min_out, path, self._wallet, deadline
            ).build_transaction({
                "from": self._wallet,
                "nonce": nonce,
                "gas": 300_000,
                "gasPrice": self._w3.eth.gas_price,
                "chainId": 97,
            })
        else:
            # Token → Token
            sell_decimals = self._get_decimals(sell_addr)
            amount_raw = int(amount * Decimal(10 ** sell_decimals))
            self._approve_and_sign(sell_addr, amount_raw)
            nonce = self._w3.eth.get_transaction_count(self._wallet)

            path = [
                Web3.to_checksum_address(sell_addr),
                Web3.to_checksum_address(buy_addr),
            ]
            try:
                amounts_out = self._router.functions.getAmountsOut(amount_raw, path).call()
            except Exception:
                # Route via WBNB if direct pair missing
                path = [
                    Web3.to_checksum_address(sell_addr),
                    Web3.to_checksum_address(_WBNB_TESTNET),
                    Web3.to_checksum_address(buy_addr),
                ]
                amounts_out = self._router.functions.getAmountsOut(amount_raw, path).call()

            min_out = int(amounts_out[-1] * (1 - slippage / 100))
            tx = self._router.functions.swapExactTokensForTokens(
                amount_raw, min_out, path, self._wallet, deadline
            ).build_transaction({
                "from": self._wallet,
                "nonce": nonce,
                "gas": 300_000,
                "gasPrice": self._w3.eth.gas_price,
                "chainId": 97,
            })

        signed = self._account.sign_transaction(tx)
        tx_hash = self._w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = self._w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)

        if receipt.status != 1:
            raise RuntimeError(
                f"TestnetExecutor.swap: tx reverted. hash={tx_hash.hex()}"
            )

        buy_decimals = 18 if is_buy_native else self._get_decimals(buy_addr)
        buy_amount = Decimal(str(amounts_out[-1])) / Decimal(10 ** buy_decimals)

        logger.info(
            "[TESTNET] swapped %s %s → %s %s | tx=%s",
            amount, sell_sym, buy_amount, buy_sym, tx_hash.hex()[:20] + "...",
        )
        return SwapResult(
            tx_hash=tx_hash.hex(),
            sell_symbol=sell_sym,
            buy_symbol=buy_sym,
            sell_amount=amount,
            buy_amount=buy_amount,
            provider="pancakeswap-v2-testnet",
            chain="bsc-testnet",
            dry_run=False,
            raw={"receipt_status": receipt.status, "tx_hash": tx_hash.hex()},
        )

    def balance(self, token: str) -> Decimal:
        """
        Return token balance on BSC testnet.

        Returns Decimal("0") if token is unknown or not available on testnet.
        """
        self._require_available()

        sym = token.upper()
        if sym in ("BNB",):
            raw = self._w3.eth.get_balance(Web3.to_checksum_address(self._wallet))
            return Decimal(str(raw)) / Decimal(10 ** 18)

        addr = self._resolve_address(token)
        if addr is None:
            logger.warning("TestnetExecutor.balance: %r not on testnet — returning 0", token)
            return Decimal("0")

        return _erc20_balance(self._w3, addr, self._wallet)

    def nav(self) -> Decimal:
        """
        Approximate NAV on testnet: USDT balance.

        BNB/USDT price oracle is unreliable on testnet, so we report
        only the USDT balance as a conservative USD proxy.
        """
        self._require_available()
        return self.balance("USDT")


# ---------------------------------------------------------------------------
# LiveExecutor
# ---------------------------------------------------------------------------


class LiveExecutor:
    """
    Competition-grade live execution via TwakExecutor.

    This is the ONLY path that routes real trades through `twak swap`.
    Requires TWAK creds + TWAK_WALLET_PASSWORD set in build/.env (or OS keychain).
    """

    def __init__(self, settings: Settings, profile: Optional[str] = None) -> None:
        self._twak = TwakExecutor(settings, profile=profile)
        self._portfolio_cache: Optional[dict] = None
        self._portfolio_ts: float = 0.0
        self._portfolio_ttl: float = 30.0

    def _get_portfolio(self) -> dict:
        """Fetch portfolio with a 30s TTL cache."""
        now = time.monotonic()
        if self._portfolio_cache is None or (now - self._portfolio_ts) > self._portfolio_ttl:
            try:
                self._portfolio_cache = self._twak.portfolio()
                self._portfolio_ts = now
            except Exception as exc:
                logger.warning("LiveExecutor.portfolio() error: %s", exc)
                self._portfolio_cache = {}
        return self._portfolio_cache or {}

    def swap(
        self,
        sell: str,
        buy: str,
        amount: Decimal,
        slippage: float = 1.0,
    ) -> SwapResult:
        """
        Execute a LIVE swap via `twak swap` CLI.

        This moves real funds. Requires TWAK_WALLET_PASSWORD configured.
        Returns SwapResult with dry_run=False and a real tx_hash on success.
        """
        result = self._twak.swap(sell, buy, amount, slippage, dry_run=False)
        logger.info(
            "[LIVE] swapped %s %s → %s %s | tx=%s",
            amount, sell.upper(), result.buy_amount, buy.upper(), result.tx_hash,
        )
        return result

    def balance(self, token: str) -> Decimal:
        """
        Return token balance from TWAK portfolio.

        Falls back to Decimal("0") if portfolio is unavailable.
        """
        portfolio = self._get_portfolio()
        if token.startswith("0x"):
            logger.warning(
                "LiveExecutor.balance(): 0x address %s — TWAK portfolio uses symbols; returning 0",
                token,
            )
            return Decimal("0")
        return _parse_portfolio_balance(portfolio, token.upper())

    def nav(self) -> Decimal:
        """
        Return total USD NAV from TWAK portfolio.

        Falls back to Decimal("0") on error.
        """
        portfolio = self._get_portfolio()
        return _sum_portfolio_usd(portfolio)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def make_executor(
    mode: str,
    settings: Settings,
    profile: Optional[str] = None,
    fork_rpc: str = "http://127.0.0.1:8546",
    tenderly_rpc: Optional[str] = None,
) -> Executor:
    """
    Create an Executor for the requested mode.

    Args:
        mode:         "paper" | "fork" | "tenderly" | "testnet" | "live"
        settings:     Loaded Settings (from shared.config.load_env()).
        profile:      TWAK profile name for paper/live modes ("main", "sk", "aarav").
                      None uses the ambient HOME.
        fork_rpc:     Anvil fork RPC URL (fork mode only). If this URL points to a
                      Tenderly endpoint (host contains "tenderly"), TenderlyExecutor
                      is used automatically.
        tenderly_rpc: Explicit Tenderly Virtual TestNet admin RPC URL. If provided
                      in fork mode, routes to TenderlyExecutor. Falls back to the
                      TENDERLY_RPC_URL environment variable if neither arg is set.

    Returns:
        An Executor instance implementing swap(), balance(), nav().

    Raises:
        ExecutorUnavailableError: If the requested backend cannot initialise
            (e.g. fork: anvil not running; testnet: no key; live: no wallet;
             tenderly: TENDERLY_RPC_URL not set or endpoint unreachable).
        ValueError: For unknown mode strings.

    Examples::

        # Pre-flight paper testing (no funds, real mainnet quotes):
        ex = make_executor("paper", settings)
        result = ex.swap("USDT", "BNB", Decimal("100"))

        # Local anvil fork testing (real swaps on Anvil BSC fork):
        ex = make_executor("fork", settings)
        result = ex.swap("USDT", "BNB", Decimal("100"))

        # Tenderly Virtual TestNet (explicit mode):
        ex = make_executor("tenderly", settings)
        result = ex.swap("USDT", "BNB", Decimal("100"))

        # Tenderly via fork mode with explicit RPC:
        ex = make_executor("fork", settings, fork_rpc=TENDERLY_RPC_URL)
        result = ex.swap("USDT", "BNB", Decimal("100"))

        # BSC testnet (real txs, throwaway key):
        ex = make_executor("testnet", settings)
        result = ex.swap("USDT", "CAKE", Decimal("10"))

        # Competition live (real $, twak CLI):
        ex = make_executor("live", settings, profile="main")
        result = ex.swap("USDT", "BNB", Decimal("100"))
    """
    mode = mode.lower().strip()

    if mode == "paper":
        logger.info("make_executor: creating PaperExecutor (profile=%r)", profile)
        return PaperExecutor(settings, profile=profile)

    elif mode == "tenderly":
        # Resolve Tenderly RPC: arg > env var
        rpc = tenderly_rpc or os.environ.get("TENDERLY_RPC_URL", "")
        if not rpc:
            raise ExecutorUnavailableError(
                "tenderly: TENDERLY_RPC_URL not set. "
                "Add TENDERLY_RPC_URL=<Virtual TestNet admin RPC> to build/.env. "
                "Get it from https://dashboard.tenderly.co → Virtual TestNets → RPC."
            )
        logger.info("make_executor: creating TenderlyExecutor (rpc=%s)", rpc[:40] + "...")
        return TenderlyExecutor(settings, tenderly_rpc=rpc)

    elif mode == "fork":
        # "fork" = local anvil by default. Tenderly only when explicitly requested
        # (tenderly_rpc arg, or a fork_rpc that is itself a Tenderly URL) — NOT
        # silently via the TENDERLY_RPC_URL env var, else an explicit localhost
        # fork_rpc gets hijacked to Tenderly. Use mode="tenderly" for Tenderly.
        effective_rpc = tenderly_rpc or fork_rpc

        if _is_tenderly_rpc(effective_rpc):
            logger.info(
                "make_executor: fork_rpc looks like Tenderly — creating TenderlyExecutor (%s)",
                effective_rpc[:40] + "...",
            )
            return TenderlyExecutor(settings, tenderly_rpc=effective_rpc)

        logger.info(
            "make_executor: creating ForkExecutor (fork_rpc=%s)", effective_rpc
        )
        return ForkExecutor(settings, fork_rpc=effective_rpc)

    elif mode == "testnet":
        logger.info("make_executor: creating TestnetExecutor")
        return TestnetExecutor(settings)

    elif mode == "live":
        logger.info(
            "make_executor: creating LiveExecutor (profile=%r) — REAL FUNDS", profile
        )
        return LiveExecutor(settings, profile=profile)

    else:
        raise ValueError(
            f"make_executor: unknown mode {mode!r}. "
            "Valid modes: 'paper', 'fork', 'tenderly', 'testnet', 'live'."
        )
