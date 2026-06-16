"""
Integration test: real USDT→WBNB swap on a Tenderly Virtual TestNet BSC fork.

Prerequisites:
  1. TENDERLY_RPC_URL set in build/.env (Tenderly Virtual TestNet admin RPC)
  2. AGENT_WALLET_ADDRESS set in build/.env

Skip gracefully if:
  - TENDERLY_RPC_URL is not set in build/.env
  - Tenderly RPC is unreachable

The test uses Tenderly cheat RPCs to fund the wallet (no whale impersonation,
no private key), then executes a real USDT→WBNB swap via PancakeSwap V2.

Why Tenderly over local anvil?
  - Reliable balance seeding via tenderly_setErc20Balance (no whale dependency)
  - Persistent fork state accessible from any machine
  - Tenderly dashboard shows shareable visual on-chain proof for demos
  - Simulated transactions visible in Tenderly UI for debugging

Run against Tenderly:
    TENDERLY_RPC_URL=<admin rpc> .venv/bin/pytest packages/shared/tests/test_tenderly_swap.py -v
"""

import json
import os
import urllib.error
import urllib.request
from decimal import Decimal

import pytest
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TEST_ADDRESS = Web3.to_checksum_address("0x23D9075802101C1fdA3778656c7d30f53a6809c4")  # AEGIS wallet
PANCAKE_V2_ROUTER = Web3.to_checksum_address("0x10ED43C718714eb63d5aA57B78B54704E256024E")
WBNB = Web3.to_checksum_address("0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c")
USDT = Web3.to_checksum_address("0x55d398326f99059fF775485246999027B3197955")  # 18 decimals

BSC_CHAIN_ID = 56

# ---------------------------------------------------------------------------
# Minimal ABIs
# ---------------------------------------------------------------------------

ERC20_ABI = [
    {
        "name": "balanceOf",
        "type": "function",
        "inputs": [{"name": "account", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
        "stateMutability": "view",
    },
    {
        "name": "approve",
        "type": "function",
        "inputs": [
            {"name": "spender", "type": "address"},
            {"name": "amount", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "bool"}],
        "stateMutability": "nonpayable",
    },
]

PANCAKE_V2_ROUTER_ABI = [
    {
        "name": "getAmountsOut",
        "type": "function",
        "inputs": [
            {"name": "amountIn", "type": "uint256"},
            {"name": "path", "type": "address[]"},
        ],
        "outputs": [{"name": "amounts", "type": "uint256[]"}],
        "stateMutability": "view",
    },
    {
        "name": "swapExactTokensForTokens",
        "type": "function",
        "inputs": [
            {"name": "amountIn", "type": "uint256"},
            {"name": "amountOutMin", "type": "uint256"},
            {"name": "path", "type": "address[]"},
            {"name": "to", "type": "address"},
            {"name": "deadline", "type": "uint256"},
        ],
        "outputs": [{"name": "amounts", "type": "uint256[]"}],
        "stateMutability": "nonpayable",
    },
]

# ---------------------------------------------------------------------------
# Resolve Tenderly RPC from .env
# ---------------------------------------------------------------------------

def _load_tenderly_rpc() -> str:
    """Read TENDERLY_RPC_URL from build/.env. Returns empty string if not set."""
    env_file = os.path.join(
        os.path.dirname(__file__), "..", "..", "..", ".env"
    )
    env_file = os.path.normpath(env_file)
    if os.path.exists(env_file):
        with open(env_file) as f:
            for line in f:
                line = line.strip()
                if line.startswith("TENDERLY_RPC_URL="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    # Also accept from environment directly
    return os.environ.get("TENDERLY_RPC_URL", "")


_TENDERLY_RPC_URL = _load_tenderly_rpc()


def _is_tenderly_available() -> bool:
    """Return True if TENDERLY_RPC_URL is set and the endpoint responds."""
    if not _TENDERLY_RPC_URL:
        return False
    payload = json.dumps(
        {"jsonrpc": "2.0", "method": "eth_chainId", "params": [], "id": 1}
    ).encode()
    req = urllib.request.Request(
        _TENDERLY_RPC_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read())
            chain_id = int(body["result"], 16)
            return chain_id == BSC_CHAIN_ID
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Skip marker — evaluated at collection time
# ---------------------------------------------------------------------------

pytestmark = pytest.mark.skipif(
    not _is_tenderly_available(),
    reason=(
        "TENDERLY_RPC_URL not set or Tenderly Virtual TestNet unreachable. "
        "Add TENDERLY_RPC_URL=<admin rpc> to build/.env to run Tenderly tests. "
        "Get the RPC from: https://dashboard.tenderly.co -> Virtual TestNets -> RPC"
    ),
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def w3():
    """Web3 instance connected to the Tenderly Virtual TestNet."""
    web3 = Web3(Web3.HTTPProvider(_TENDERLY_RPC_URL, request_kwargs={"timeout": 15}))
    web3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC is POA
    if not web3.is_connected():
        pytest.skip(f"Cannot connect to Tenderly RPC: {_TENDERLY_RPC_URL[:60]}...")
    return web3


# ---------------------------------------------------------------------------
# Helper: fund via Tenderly cheat RPCs
# ---------------------------------------------------------------------------


def _tenderly_set_balance_bnb(w3: Web3, address: str, amount_bnb: Decimal) -> None:
    """Set native BNB balance via tenderly_setBalance."""
    amount_wei = int(amount_bnb * Decimal(10 ** 18))
    w3.provider.make_request(  # type: ignore[union-attr]
        "tenderly_setBalance", [address, hex(amount_wei)]
    )


def _tenderly_set_erc20_balance(w3: Web3, token: str, address: str, amount_human: Decimal, decimals: int = 18) -> None:
    """
    Set ERC-20 balance via Tenderly cheat RPC.

    Primary: tenderly_setErc20Balance(token, address, hexAmount)
    Fallback: tenderly_addErc20Balance(token, address, hexAmount)
    # CONFIRM: tenderly_setErc20Balance is the documented canonical method for
    # Tenderly Virtual TestNet balance seeding (replaces the full slot storage).
    """
    amount_raw = int(amount_human * Decimal(10 ** decimals))
    hex_amount = hex(amount_raw)
    checksum_token = Web3.to_checksum_address(token)
    checksum_addr = Web3.to_checksum_address(address)

    result = w3.provider.make_request(  # type: ignore[union-attr]
        "tenderly_setErc20Balance",
        [checksum_token, checksum_addr, hex_amount],
    )
    if result.get("error"):
        # Fallback to addErc20Balance
        result = w3.provider.make_request(  # type: ignore[union-attr]
            "tenderly_addErc20Balance",
            [checksum_token, checksum_addr, hex_amount],
        )
        if result.get("error"):
            raise RuntimeError(
                f"Both tenderly_setErc20Balance and tenderly_addErc20Balance failed "
                f"for token={token}: {result['error']}"
            )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestTenderlySwap:
    """Integration tests for real PancakeSwap V2 swaps on a Tenderly Virtual TestNet."""

    def test_tenderly_chain_id(self, w3: Web3):
        """Tenderly fork should report chainId 56 (BSC mainnet)."""
        chain_id = w3.eth.chain_id
        assert chain_id == BSC_CHAIN_ID, (
            f"Expected chainId {BSC_CHAIN_ID} (BSC mainnet), got {chain_id}. "
            "Ensure the Tenderly Virtual TestNet forks BSC mainnet."
        )
        print(f"\nchainId: {chain_id} (BSC mainnet confirmed on Tenderly)")

    def test_tenderly_set_balances(self, w3: Web3):
        """Fund TEST_ADDRESS via Tenderly cheat RPCs and verify balances."""
        # Fund BNB for gas
        _tenderly_set_balance_bnb(w3, TEST_ADDRESS, Decimal("2"))
        bnb_balance = w3.eth.get_balance(Web3.to_checksum_address(TEST_ADDRESS))
        assert bnb_balance >= int(Decimal("1") * 10 ** 18), (
            f"BNB balance too low after tenderly_setBalance: {bnb_balance}"
        )
        print(f"\nBNB balance set: {bnb_balance / 1e18:.4f} BNB")

        # Fund USDT
        _tenderly_set_erc20_balance(w3, USDT, TEST_ADDRESS, Decimal("500"))
        usdt_contract = w3.eth.contract(address=USDT, abi=ERC20_ABI)
        usdt_balance = usdt_contract.functions.balanceOf(TEST_ADDRESS).call()
        assert usdt_balance >= int(Decimal("100") * 10 ** 18), (
            f"USDT balance too low after tenderly_setErc20Balance: {usdt_balance}"
        )
        print(f"USDT balance set: {usdt_balance / 1e18:.2f} USDT")

    def test_tenderly_usdt_to_wbnb_swap(self, w3: Web3):
        """
        Real USDT→WBNB swap on Tenderly Virtual TestNet.

        Proves the full fund-via-cheat-rpc → approve → swap → receipt loop works
        on a hosted BSC fork without whale impersonation or a private key.
        The Tenderly dashboard shows a shareable visual trace of the swap.
        """
        usdt_contract = w3.eth.contract(address=USDT, abi=ERC20_ABI)
        wbnb_contract = w3.eth.contract(address=WBNB, abi=ERC20_ABI)
        router = w3.eth.contract(address=PANCAKE_V2_ROUTER, abi=PANCAKE_V2_ROUTER_ABI)

        # Fund wallet via Tenderly cheat RPCs
        _tenderly_set_balance_bnb(w3, TEST_ADDRESS, Decimal("2"))
        _tenderly_set_erc20_balance(w3, USDT, TEST_ADDRESS, Decimal("200"))

        usdt_before = usdt_contract.functions.balanceOf(TEST_ADDRESS).call()
        wbnb_before = wbnb_contract.functions.balanceOf(TEST_ADDRESS).call()

        swap_amount = 50 * 10 ** 18  # 50 USDT

        # Quote from PancakeSwap — real BSC mainnet liquidity (forked)
        amounts_out = router.functions.getAmountsOut(
            swap_amount, [USDT, WBNB]
        ).call()
        expected_wbnb = amounts_out[1]
        min_out = int(expected_wbnb * 0.99)  # 1% slippage

        deadline = w3.eth.get_block("latest")["timestamp"] + 300

        # Impersonate wallet — no private key needed on Tenderly
        w3.provider.make_request(  # type: ignore[union-attr]
            "anvil_impersonateAccount", [TEST_ADDRESS]
        )
        try:
            # Approve router
            usdt_contract.functions.approve(
                PANCAKE_V2_ROUTER, swap_amount
            ).transact({"from": TEST_ADDRESS, "gas": 100_000})

            # Execute swap
            tx_hash = router.functions.swapExactTokensForTokens(
                swap_amount,
                min_out,
                [USDT, WBNB],
                TEST_ADDRESS,
                deadline,
            ).transact({"from": TEST_ADDRESS, "gas": 300_000})

            receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)
        finally:
            w3.provider.make_request(  # type: ignore[union-attr]
                "anvil_stopImpersonatingAccount", [TEST_ADDRESS]
            )

        usdt_after = usdt_contract.functions.balanceOf(TEST_ADDRESS).call()
        wbnb_after = wbnb_contract.functions.balanceOf(TEST_ADDRESS).call()

        # Assertions
        assert receipt["status"] == 1, (
            f"Swap tx reverted on Tenderly: {receipt['transactionHash'].hex()}"
        )
        assert wbnb_after > wbnb_before, (
            f"WBNB balance did not increase (before={wbnb_before}, after={wbnb_after})"
        )
        usdt_spent = usdt_before - usdt_after
        assert 49 * 10 ** 18 <= usdt_spent <= 51 * 10 ** 18, (
            f"USDT decrease unexpectedly large/small: {usdt_spent / 1e18:.4f} USDT"
        )

        wbnb_received = wbnb_after - wbnb_before
        print(
            f"\n[Tenderly] Swapped {usdt_spent / 1e18:.2f} USDT"
            f" -> {wbnb_received / 1e18:.6f} WBNB"
            f" | tx={receipt['transactionHash'].hex()}"
        )
        print(f"[Tenderly] View on dashboard: check your Virtual TestNet transaction list")
        print(f"[Tenderly] RPC: {_TENDERLY_RPC_URL[:60]}...")

    def test_tenderly_executor_swap(self, w3: Web3):
        """
        End-to-end test using TenderlyExecutor from shared.execution.

        Verifies that make_executor('tenderly', ...) produces a working executor
        that can fund, swap, and read balances via the Tenderly Virtual TestNet.
        """
        from shared.config import load_env
        from shared.execution import TenderlyExecutor

        settings = load_env()

        # Override agent wallet to TEST_ADDRESS for this test
        import dataclasses
        settings_with_addr = dataclasses.replace(
            settings, agent_wallet_address=TEST_ADDRESS
        )

        executor = TenderlyExecutor(settings_with_addr, tenderly_rpc=_TENDERLY_RPC_URL)

        # Fund via cheat RPCs
        executor.fund_gas(Decimal("2"))
        executor.fund_token(USDT, Decimal("200"))

        usdt_before = executor.balance("USDT")
        assert usdt_before >= Decimal("100"), (
            f"USDT balance insufficient for swap test: {usdt_before}"
        )

        # Execute real swap
        result = executor.swap("USDT", "WBNB", Decimal("50"), slippage=1.0)

        assert result.dry_run is False, "TenderlyExecutor should produce a real (not dry-run) swap"
        assert result.tx_hash is not None, "Expected a real tx_hash from Tenderly swap"
        assert result.buy_amount > Decimal("0"), "Expected WBNB received > 0"

        usdt_after = executor.balance("USDT")
        assert usdt_after < usdt_before, (
            f"USDT should have decreased after swap (before={usdt_before}, after={usdt_after})"
        )

        print(
            f"\n[TenderlyExecutor] {result.sell_amount} USDT -> {result.buy_amount:.6f} WBNB"
            f" | tx={result.tx_hash}"
        )
        print(f"[TenderlyExecutor] provider={result.provider} chain={result.chain}")
