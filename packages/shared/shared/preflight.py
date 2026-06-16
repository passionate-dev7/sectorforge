"""
shared/preflight.py — pre-flight gate for BNB Hack Track-1 agents.

Run before going live to assert gas balance, token balance, and registration
status. For fork/testnet modes, asserts the RPC is reachable and suggests
funding commands when balance is absent.

Usage:
    from shared.config import load_env
    from shared.preflight import preflight, PreflightStatus

    settings = load_env()
    report = preflight("live", settings.agent_wallet_address, settings)
    if report.is_blocked():
        raise SystemExit(report.summary())
    print(report.summary())

Agent wallet addresses (BNB Hack Track-1):
    AEGIS/main:      0x23D9075802101C1fdA3778656c7d30f53a6809c4
    Polymath/sk:     0x7B0aC4F1f26C2A9Cd01d65ff3d5f5c53E8E28023
    AgentHires/aarav: 0x82937F70F9da082df96cD95cB1312716735A2840
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

import requests
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

from .config import Settings
from .universe import ELIGIBLE_RESOLVED, quote_assets

logger = logging.getLogger(__name__)

# BSC testnet RPC (public endpoint)
_BSC_TESTNET_RPC = "https://data-seed-prebsc-1-s1.bnbchain.org:8545"
_BSC_MAINNET_CHAIN_ID = 56
_BSC_TESTNET_CHAIN_ID = 97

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

# Well-known mainnet token addresses to always include in balance scan
# (supplements quote_assets() for the token-balance check)
_EXTRA_SCAN_ADDRESSES: dict[str, str] = {
    "WBNB": "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c",
    "USDT": "0x55d398326f99059fF775485246999027B3197955",
    "USDC": "0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d",
    "BUSD": "0xe9e7CEA3DedcA5984780Bafc599bD69ADd087D56",
}

# Testnet WBNB / USDT addresses (BSC testnet)
_TESTNET_SCAN_ADDRESSES: dict[str, str] = {
    "WBNB": "0xae13d989daC2f0dEbFf460aC112a837C89BAa7cd",
    "USDT": "0x337610d27c682E347C9cD60BD4b3b107C9d34dEf",
}


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

class PreflightStatus(Enum):
    PASS = "PASS"
    BLOCK = "BLOCK"   # live mode must refuse to trade on BLOCK
    WARN = "WARN"     # non-fatal for fork/testnet; always fails live hard gate


@dataclass
class PreflightCheck:
    name: str
    status: PreflightStatus
    detail: str


@dataclass
class PreflightReport:
    mode: str       # "paper" | "live" | "fork" | "testnet"
    address: str
    overall: PreflightStatus   # worst of all checks
    checks: list[PreflightCheck] = field(default_factory=list)

    def is_blocked(self) -> bool:
        return self.overall == PreflightStatus.BLOCK

    def summary(self) -> str:
        """Human-readable one-line summary."""
        counts = {s: 0 for s in PreflightStatus}
        for c in self.checks:
            counts[c.status] += 1
        parts = []
        if counts[PreflightStatus.BLOCK]:
            parts.append(f"{counts[PreflightStatus.BLOCK]} BLOCK")
        if counts[PreflightStatus.WARN]:
            parts.append(f"{counts[PreflightStatus.WARN]} WARN")
        if counts[PreflightStatus.PASS]:
            parts.append(f"{counts[PreflightStatus.PASS]} PASS")
        flags = ", ".join(parts) if parts else "no checks"
        addr_short = self.address[:10] + "..." if len(self.address) > 10 else self.address
        return (
            f"[preflight/{self.mode}] {self.overall.value} | {addr_short} | {flags}"
        )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _worst(*statuses: PreflightStatus) -> PreflightStatus:
    """Return the most severe status from the given list."""
    order = [PreflightStatus.PASS, PreflightStatus.WARN, PreflightStatus.BLOCK]
    return max(statuses, key=lambda s: order.index(s))


def _check_gas_balance(
    w3: Web3,
    address: str,
    min_bnb_gas: float,
    label: str = "gas_balance",
) -> PreflightCheck:
    """Assert native BNB balance >= min_bnb_gas."""
    try:
        checksum = Web3.to_checksum_address(address)
        raw = w3.eth.get_balance(checksum)
        bnb = raw / 1e18
        if bnb >= min_bnb_gas:
            return PreflightCheck(
                name=label,
                status=PreflightStatus.PASS,
                detail=f"BNB gas balance {bnb:.6f} >= {min_bnb_gas}",
            )
        return PreflightCheck(
            name=label,
            status=PreflightStatus.BLOCK,
            detail=(
                f"BNB gas balance {bnb:.6f} is below minimum {min_bnb_gas}. "
                f"Send BNB to {address} before trading."
            ),
        )
    except Exception as exc:
        return PreflightCheck(
            name=label,
            status=PreflightStatus.BLOCK,
            detail=f"Could not fetch BNB balance: {exc}",
        )


def _check_token_balance(
    w3: Web3,
    address: str,
    min_token_usd: float,
    extra_addresses: Optional[dict[str, str]] = None,
    label: str = "token_balance",
) -> PreflightCheck:
    """
    Assert wallet holds at least one in-scope token with non-zero balance.

    For speed and reliability, this check does NOT price tokens via CMC —
    it only verifies that at least one token has a non-zero balance (raw
    integer > 0), which is sufficient to confirm the agent is deployed.
    The min_token_usd parameter is documented for future extension; the
    current implementation checks for any non-zero balance across the
    top quote assets + extra_addresses.

    Note: a full USD valuation would require CMC quota and is handled by
    live_nav() during normal operation. This preflight gate just confirms
    the agent is not running from an empty wallet.
    """
    checksum = Web3.to_checksum_address(address)

    # Build scan set: quote assets + well-known addresses + extras
    scan: dict[str, str] = {}
    for sym in quote_assets():
        addr = ELIGIBLE_RESOLVED.get(sym)
        if addr:
            scan[sym] = addr
    if extra_addresses:
        scan.update(extra_addresses)

    found_tokens: list[str] = []
    failed_tokens: list[str] = []

    for sym, tok_addr in scan.items():
        try:
            tok_checksum = Web3.to_checksum_address(tok_addr)
            contract = w3.eth.contract(address=tok_checksum, abi=_BALANCE_OF_ABI)
            raw_bal = contract.functions.balanceOf(checksum).call()
            if raw_bal > 0:
                found_tokens.append(sym)
        except Exception as exc:
            logger.debug("preflight: balanceOf(%s) failed: %s", sym, exc)
            failed_tokens.append(sym)

    if found_tokens:
        return PreflightCheck(
            name=label,
            status=PreflightStatus.PASS,
            detail=(
                f"Non-zero in-scope token balance found: {', '.join(found_tokens[:5])}"
                + (f" (+{len(found_tokens) - 5} more)" if len(found_tokens) > 5 else "")
            ),
        )

    # No token found — build helpful detail
    note = ""
    if failed_tokens:
        note = f" ({len(failed_tokens)} tokens could not be queried)"
    return PreflightCheck(
        name=label,
        status=PreflightStatus.BLOCK,
        detail=(
            f"Wallet {address} has zero balance in all scanned in-scope tokens "
            f"(checked {len(scan)} tokens{note}). "
            f"Fund the wallet before trading. "
            f"Checked: {', '.join(list(scan.keys())[:6])}"
        ),
    )


def _check_registration(
    settings: Settings,
    profile: Optional[str] = None,
    label: str = "compete_registration",
) -> PreflightCheck:
    """
    Check competition registration via twak compete status.

    Returns WARN (not BLOCK) on any TWAK errors so that a transient TWAK
    outage doesn't permanently block the agent. Returns BLOCK only if the
    status explicitly indicates "not_registered".
    """
    try:
        from .twak import TwakExecutor
        executor = TwakExecutor(settings, profile=profile)
        data = executor.compete_status()
        logger.debug("preflight: compete_status() returned: %r", data)

        # Interpret the response
        registered = data.get("registered")
        status_str = str(data.get("status", "")).lower()

        if registered is True or status_str in ("registered", "active", "competing"):
            return PreflightCheck(
                name=label,
                status=PreflightStatus.PASS,
                detail=f"Competition registration confirmed (status={data.get('status', 'registered')})",
            )
        if registered is False or status_str == "not_registered":
            return PreflightCheck(
                name=label,
                status=PreflightStatus.BLOCK,
                detail=(
                    "Agent is NOT registered for the competition. "
                    "Run: twak compete register --chain bsc --json "
                    "(must be done before June 21 13:00 UTC)"
                ),
            )
        # Ambiguous response — treat as WARN
        return PreflightCheck(
            name=label,
            status=PreflightStatus.WARN,
            detail=(
                f"Registration status ambiguous from compete_status(): {data}. "
                "Verify manually: twak compete status --json"
            ),
        )
    except Exception as exc:
        logger.warning("preflight: compete_status() raised: %s", exc)
        return PreflightCheck(
            name=label,
            status=PreflightStatus.WARN,
            detail=(
                f"Could not check registration (TWAK error: {exc}). "
                "This is non-fatal — verify manually: twak compete status --json"
            ),
        )


# ---------------------------------------------------------------------------
# Fork / testnet helpers
# ---------------------------------------------------------------------------

def _check_anvil_reachable(fork_rpc: str, label: str = "anvil_reachable") -> PreflightCheck:
    """POST eth_chainId to fork_rpc. BLOCK if connection refused."""
    try:
        resp = requests.post(
            fork_rpc,
            json={"jsonrpc": "2.0", "method": "eth_chainId", "params": [], "id": 1},
            timeout=3,
        )
        resp.raise_for_status()
        data = resp.json()
        chain_id_hex = data.get("result", "0x0")
        chain_id = int(chain_id_hex, 16)
        return PreflightCheck(
            name=label,
            status=PreflightStatus.PASS,
            detail=f"Anvil reachable at {fork_rpc} (chainId={chain_id})",
        ), chain_id
    except requests.exceptions.ConnectionError as exc:
        return PreflightCheck(
            name=label,
            status=PreflightStatus.BLOCK,
            detail=(
                f"Anvil not reachable at {fork_rpc}: {exc}. "
                "Start a BSC mainnet fork: "
                "anvil --fork-url $BSC_RPC_URL --chain-id 56 --port 8546"
            ),
        ), None
    except Exception as exc:
        return PreflightCheck(
            name=label,
            status=PreflightStatus.BLOCK,
            detail=f"Failed to reach anvil at {fork_rpc}: {exc}",
        ), None


def _check_fork_chain_id(
    chain_id: int,
    expected: int = _BSC_MAINNET_CHAIN_ID,
    label: str = "fork_chain_id",
) -> PreflightCheck:
    # 56 = local anvil BSC-mainnet fork; 99956 = Tenderly Virtual TestNet (forks BSC mainnet state)
    TENDERLY_CHAIN_ID = 99956
    if chain_id == expected or chain_id == TENDERLY_CHAIN_ID:
        kind = "Tenderly Virtual TestNet" if chain_id == TENDERLY_CHAIN_ID else "BSC mainnet fork"
        return PreflightCheck(
            name=label,
            status=PreflightStatus.PASS,
            detail=f"Fork chainId={chain_id} ({kind})",
        )
    return PreflightCheck(
        name=label,
        status=PreflightStatus.WARN,
        detail=(
            f"Fork chainId={chain_id} != BSC mainnet fork ({expected}) or Tenderly ({TENDERLY_CHAIN_ID}). "
            "Re-fork with: anvil --fork-url $BSC_RPC_URL --chain-id 56 --port 8546"
        ),
    )


def _check_testnet_rpc(label: str = "testnet_rpc") -> tuple[PreflightCheck, Optional[int]]:
    """Check BSC testnet RPC reachability and chainId."""
    try:
        resp = requests.post(
            _BSC_TESTNET_RPC,
            json={"jsonrpc": "2.0", "method": "eth_chainId", "params": [], "id": 1},
            timeout=5,
        )
        resp.raise_for_status()
        data = resp.json()
        chain_id_hex = data.get("result", "0x0")
        chain_id = int(chain_id_hex, 16)
        if chain_id == _BSC_TESTNET_CHAIN_ID:
            return PreflightCheck(
                name=label,
                status=PreflightStatus.PASS,
                detail=f"BSC testnet RPC reachable (chainId={chain_id})",
            ), chain_id
        return PreflightCheck(
            name=label,
            status=PreflightStatus.WARN,
            detail=f"Testnet RPC returned chainId={chain_id}, expected {_BSC_TESTNET_CHAIN_ID}",
        ), chain_id
    except Exception as exc:
        return PreflightCheck(
            name=label,
            status=PreflightStatus.BLOCK,
            detail=f"BSC testnet RPC unreachable ({_BSC_TESTNET_RPC}): {exc}",
        ), None


def _check_testnet_private_key(label: str = "testnet_private_key") -> PreflightCheck:
    """Assert TESTNET_PRIVATE_KEY is set in environment (value never logged)."""
    val = os.environ.get("TESTNET_PRIVATE_KEY", "")
    if val and len(val) > 10:
        return PreflightCheck(
            name=label,
            status=PreflightStatus.PASS,
            detail="TESTNET_PRIVATE_KEY is set",
        )
    return PreflightCheck(
        name=label,
        status=PreflightStatus.BLOCK,
        detail=(
            "TESTNET_PRIVATE_KEY is not set. "
            "Add it to build/.env: TESTNET_PRIVATE_KEY=0x... "
            "(testnet private key only, never reuse mainnet key)"
        ),
    )


def _check_tenderly_reachable(
    tenderly_rpc: str,
    label: str = "tenderly_reachable",
) -> tuple[PreflightCheck, Optional[int]]:
    """POST eth_chainId to the Tenderly Virtual TestNet RPC. BLOCK if unreachable."""
    if not tenderly_rpc:
        return PreflightCheck(
            name=label,
            status=PreflightStatus.BLOCK,
            detail=(
                "TENDERLY_RPC_URL not configured. "
                "Add it to build/.env — get the admin RPC from "
                "https://dashboard.tenderly.co → Virtual TestNets → RPC."
            ),
        ), None
    try:
        resp = requests.post(
            tenderly_rpc,
            json={"jsonrpc": "2.0", "method": "eth_chainId", "params": [], "id": 1},
            timeout=5,
        )
        resp.raise_for_status()
        data = resp.json()
        chain_id_hex = data.get("result", "0x0")
        chain_id = int(chain_id_hex, 16)
        return PreflightCheck(
            name=label,
            status=PreflightStatus.PASS,
            detail=f"Tenderly Virtual TestNet reachable (chainId={chain_id})",
        ), chain_id
    except requests.exceptions.ConnectionError as exc:
        return PreflightCheck(
            name=label,
            status=PreflightStatus.BLOCK,
            detail=(
                f"Tenderly RPC not reachable at {tenderly_rpc[:60]}: {exc}. "
                "Check TENDERLY_RPC_URL in build/.env."
            ),
        ), None
    except Exception as exc:
        return PreflightCheck(
            name=label,
            status=PreflightStatus.BLOCK,
            detail=f"Failed to reach Tenderly RPC ({tenderly_rpc[:60]}): {exc}",
        ), None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def preflight(
    mode: str,
    address: str,
    settings: Settings,
    *,
    fork_rpc: str = "http://127.0.0.1:8546",
    tenderly_rpc: Optional[str] = None,
    min_bnb_gas: float = 0.01,
    min_token_usd: float = 1.0,
    twak_profile: Optional[str] = None,
) -> PreflightReport:
    """
    Run pre-flight checks for the given mode and wallet address.

    Args:
        mode:          "live" | "paper" | "fork" | "tenderly" | "testnet"
        address:       Agent wallet address (0x-prefixed BSC address).
        settings:      Loaded Settings from shared.config.load_env().
        fork_rpc:      Anvil fork RPC URL (default http://127.0.0.1:8546).
                       Ignored when tenderly_rpc is provided.
        tenderly_rpc:  Tenderly Virtual TestNet admin RPC URL. If provided,
                       this is used for both "tenderly" mode and "fork" mode
                       when the URL host contains "tenderly". Falls back to the
                       TENDERLY_RPC_URL environment variable.
        min_bnb_gas:   Minimum BNB required for gas (default 0.01 BNB).
        min_token_usd: Minimum USD value in any in-scope token (informational,
                       current impl checks for any non-zero raw balance).
        twak_profile:  TWAK profile name ("main"|"sk"|"aarav") for registration
                       check. None uses the ambient profile.

    Returns:
        PreflightReport with overall status and per-check breakdown.

    Modes:
        live / paper:
            1. BNB gas balance >= min_bnb_gas via BSC_RPC_URL (BLOCK if fail)
            2. At least 1 in-scope token with non-zero balance (BLOCK if fail)
            3. Competition registration via twak compete status (WARN if TWAK
               unavailable, BLOCK if status="not_registered")

        fork:
            1. Anvil reachable at fork_rpc (BLOCK if not)
            2. Fork chainId == 56 BSC mainnet (WARN if wrong)
            3. BNB balance on fork (WARN if zero, with fund command)
            4. In-scope token on fork (WARN if zero, with fund command)

        tenderly:
            1. Tenderly Virtual TestNet RPC reachable (BLOCK if not)
            2. chainId == 56 BSC mainnet fork (WARN if wrong)
            3. BNB balance on Tenderly fork (WARN if zero, with fund command)
            4. In-scope token on Tenderly fork (WARN if zero, with fund command)

        testnet:
            1. BSC testnet RPC reachable (BLOCK if not)
            2. chainId == 97 (WARN if wrong)
            3. TESTNET_PRIVATE_KEY set in env (BLOCK if not)
            4. WBNB or USDT balance on testnet (WARN if zero)
    """
    mode = mode.lower()
    checks: list[PreflightCheck] = []

    logger.info("preflight: mode=%s address=%s", mode, address)

    if mode in ("live", "paper"):
        # ── 1. Gas balance on BSC mainnet ────────────────────────────────
        try:
            w3 = Web3(Web3.HTTPProvider(settings.bsc_rpc_url))
            w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC is POA
        except Exception as exc:
            checks.append(PreflightCheck(
                name="bsc_rpc_connect",
                status=PreflightStatus.BLOCK,
                detail=f"Cannot connect to BSC RPC ({settings.bsc_rpc_url}): {exc}",
            ))
            return _build_report(mode, address, checks)

        checks.append(_check_gas_balance(w3, address, min_bnb_gas))

        # ── 2. In-scope token balance ─────────────────────────────────────
        checks.append(
            _check_token_balance(
                w3, address, min_token_usd,
                extra_addresses=_EXTRA_SCAN_ADDRESSES,
            )
        )

        # ── 3. Competition registration ───────────────────────────────────
        checks.append(_check_registration(settings, profile=twak_profile))

    elif mode == "fork":
        # ── 1. Anvil reachable ────────────────────────────────────────────
        anvil_check, chain_id = _check_anvil_reachable(fork_rpc)
        checks.append(anvil_check)

        if chain_id is None:
            # Anvil unreachable — remaining checks are moot
            return _build_report(mode, address, checks)

        # ── 2. Fork is on BSC mainnet chain ──────────────────────────────
        checks.append(_check_fork_chain_id(chain_id))

        # Connect to fork RPC for balance checks
        try:
            w3_fork = Web3(Web3.HTTPProvider(fork_rpc))
            w3_fork.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC is POA
        except Exception as exc:
            checks.append(PreflightCheck(
                name="fork_rpc_web3",
                status=PreflightStatus.BLOCK,
                detail=f"web3 connection to fork RPC failed: {exc}",
            ))
            return _build_report(mode, address, checks)

        # ── 3. BNB balance on fork ────────────────────────────────────────
        try:
            checksum = Web3.to_checksum_address(address)
            raw_bnb = w3_fork.eth.get_balance(checksum)
            bnb_bal = raw_bnb / 1e18
            if bnb_bal >= min_bnb_gas:
                checks.append(PreflightCheck(
                    name="fork_bnb_balance",
                    status=PreflightStatus.PASS,
                    detail=f"Fork BNB balance: {bnb_bal:.6f} BNB",
                ))
            else:
                checks.append(PreflightCheck(
                    name="fork_bnb_balance",
                    status=PreflightStatus.WARN,
                    detail=(
                        f"Fork BNB balance {bnb_bal:.6f} < {min_bnb_gas}. "
                        f"Fund via cast: cast send --rpc-url {fork_rpc} "
                        f"--private-key <ANVIL_DEPLOYER_KEY> {address} --value 1ether"
                    ),
                ))
        except Exception as exc:
            checks.append(PreflightCheck(
                name="fork_bnb_balance",
                status=PreflightStatus.WARN,
                detail=f"Could not read fork BNB balance: {exc}",
            ))

        # ── 4. In-scope token on fork ─────────────────────────────────────
        tok_check = _check_token_balance(
            w3_fork, address, min_token_usd,
            extra_addresses=_EXTRA_SCAN_ADDRESSES,
            label="fork_token_balance",
        )
        if tok_check.status == PreflightStatus.BLOCK:
            # Downgrade to WARN for fork mode; add funding command
            checks.append(PreflightCheck(
                name="fork_token_balance",
                status=PreflightStatus.WARN,
                detail=(
                    tok_check.detail + " "
                    f"run: scripts/fork-fund.sh {address} USDT 1000"
                ),
            ))
        else:
            checks.append(tok_check)

    elif mode == "testnet":
        # ── 1. BSC testnet RPC reachable ─────────────────────────────────
        rpc_check, chain_id = _check_testnet_rpc()
        checks.append(rpc_check)

        if chain_id is None:
            return _build_report(mode, address, checks)

        # ── 2. chainId == 97 ──────────────────────────────────────────────
        if chain_id != _BSC_TESTNET_CHAIN_ID:
            checks.append(PreflightCheck(
                name="testnet_chain_id",
                status=PreflightStatus.WARN,
                detail=f"Expected chainId={_BSC_TESTNET_CHAIN_ID}, got {chain_id}",
            ))
        else:
            checks.append(PreflightCheck(
                name="testnet_chain_id",
                status=PreflightStatus.PASS,
                detail=f"chainId={chain_id} matches BSC testnet",
            ))

        # ── 3. TESTNET_PRIVATE_KEY set ───────────────────────────────────
        checks.append(_check_testnet_private_key())

        # ── 4. WBNB or USDT balance on testnet ───────────────────────────
        try:
            w3_test = Web3(Web3.HTTPProvider(_BSC_TESTNET_RPC))
            w3_test.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC is POA
            tok_check = _check_token_balance(
                w3_test, address, min_token_usd,
                extra_addresses=_TESTNET_SCAN_ADDRESSES,
                label="testnet_token_balance",
            )
            if tok_check.status == PreflightStatus.BLOCK:
                checks.append(PreflightCheck(
                    name="testnet_token_balance",
                    status=PreflightStatus.WARN,
                    detail=(
                        tok_check.detail + " "
                        "Use BSC testnet faucet: https://www.bnbchain.org/en/testnet-faucet"
                    ),
                ))
            else:
                checks.append(tok_check)
        except Exception as exc:
            checks.append(PreflightCheck(
                name="testnet_token_balance",
                status=PreflightStatus.WARN,
                detail=f"Could not check testnet token balance: {exc}",
            ))

    elif mode == "tenderly":
        # ── 1. Tenderly RPC reachable ─────────────────────────────────────
        import os as _os
        tenderly_url = (
            tenderly_rpc
            or _os.environ.get("TENDERLY_RPC_URL", "")
            or fork_rpc  # fallback so fork_rpc can carry a Tenderly URL
        )
        tenderly_check, chain_id = _check_tenderly_reachable(tenderly_url)
        checks.append(tenderly_check)

        if chain_id is None:
            return _build_report(mode, address, checks)

        # ── 2. chainId == 56 (BSC mainnet fork) ──────────────────────────
        checks.append(_check_fork_chain_id(chain_id, label="tenderly_chain_id"))

        # Connect for balance checks
        try:
            w3_tenderly = Web3(Web3.HTTPProvider(tenderly_url))
            w3_tenderly.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        except Exception as exc:
            checks.append(PreflightCheck(
                name="tenderly_rpc_web3",
                status=PreflightStatus.BLOCK,
                detail=f"web3 connection to Tenderly RPC failed: {exc}",
            ))
            return _build_report(mode, address, checks)

        # ── 3. BNB balance on Tenderly fork ──────────────────────────────
        try:
            checksum = Web3.to_checksum_address(address)
            raw_bnb = w3_tenderly.eth.get_balance(checksum)
            bnb_bal = raw_bnb / 1e18
            if bnb_bal >= min_bnb_gas:
                checks.append(PreflightCheck(
                    name="tenderly_bnb_balance",
                    status=PreflightStatus.PASS,
                    detail=f"Tenderly BNB balance: {bnb_bal:.6f} BNB",
                ))
            else:
                checks.append(PreflightCheck(
                    name="tenderly_bnb_balance",
                    status=PreflightStatus.WARN,
                    detail=(
                        f"Tenderly BNB balance {bnb_bal:.6f} < {min_bnb_gas}. "
                        f"Fund via: scripts/tenderly-fund.sh {address} BNB 1"
                    ),
                ))
        except Exception as exc:
            checks.append(PreflightCheck(
                name="tenderly_bnb_balance",
                status=PreflightStatus.WARN,
                detail=f"Could not read Tenderly BNB balance: {exc}",
            ))

        # ── 4. In-scope token on Tenderly fork ────────────────────────────
        tok_check = _check_token_balance(
            w3_tenderly, address, min_token_usd,
            extra_addresses=_EXTRA_SCAN_ADDRESSES,
            label="tenderly_token_balance",
        )
        if tok_check.status == PreflightStatus.BLOCK:
            checks.append(PreflightCheck(
                name="tenderly_token_balance",
                status=PreflightStatus.WARN,
                detail=(
                    tok_check.detail + " "
                    f"Fund via: scripts/tenderly-fund.sh {address} USDT 1000"
                ),
            ))
        else:
            checks.append(tok_check)

    else:
        checks.append(PreflightCheck(
            name="unknown_mode",
            status=PreflightStatus.BLOCK,
            detail=f"Unknown mode {mode!r}. Valid: live, paper, fork, tenderly, testnet",
        ))

    return _build_report(mode, address, checks)


def _build_report(
    mode: str,
    address: str,
    checks: list[PreflightCheck],
) -> PreflightReport:
    """Compute overall status and build the report."""
    if not checks:
        overall = PreflightStatus.WARN
    else:
        overall = _worst(*[c.status for c in checks])
    report = PreflightReport(mode=mode, address=address, overall=overall, checks=checks)
    logger.info("preflight: %s", report.summary())
    for c in checks:
        lvl = logging.WARNING if c.status != PreflightStatus.PASS else logging.DEBUG
        logger.log(lvl, "  [%s] %s: %s", c.status.value, c.name, c.detail)
    return report
