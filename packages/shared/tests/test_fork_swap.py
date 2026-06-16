"""
Integration test: real WBNB→USDT swap on a BSC mainnet fork.

Prerequisites:
  1. BSC_RPC_URL set in build/.env
  2. anvil running: scripts/anvil-fork.sh start
  3. Address funded: scripts/fork-fund.sh 0x23D907... USDT 1000
                      scripts/fork-fund.sh 0x23D907... BNB 1

Skip gracefully if:
  - anvil is not running at http://127.0.0.1:8546
  - BSC_RPC_URL env var is not set
  - Network is unavailable (RPC unreachable)

This test does NOT use shared.execution.ForkExecutor — it tests the UNDERLYING
PancakeSwap V2 router directly via web3.py + anvil impersonation, to prove the
full swap loop works independently of our abstraction layer.
"""

import pytest
import time
import urllib.request
import urllib.error
import json
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

FORK_RPC = "http://127.0.0.1:8546"

TEST_ADDRESS = Web3.to_checksum_address("0x23D9075802101C1fdA3778656c7d30f53a6809c4")  # AEGIS wallet
PANCAKE_V2_ROUTER = Web3.to_checksum_address("0x10ED43C718714eb63d5aA57B78B54704E256024E")
WBNB = Web3.to_checksum_address("0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c")
USDT = Web3.to_checksum_address("0x55d398326f99059fF775485246999027B3197955")  # 18 decimals

# A known large USDT holder on BSC mainnet (Binance hot wallet — always has USDT)
USDT_WHALE = Web3.to_checksum_address("0x8894E0a0c962CB723c1976a4421c95949bE2D4E3")

BSC_CHAIN_ID = 56

# ---------------------------------------------------------------------------
# Minimal ABIs — only the functions exercised in these tests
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
        "name": "transfer",
        "type": "function",
        "inputs": [
            {"name": "to", "type": "address"},
            {"name": "amount", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "bool"}],
        "stateMutability": "nonpayable",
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
    {
        "name": "allowance",
        "type": "function",
        "inputs": [
            {"name": "owner", "type": "address"},
            {"name": "spender", "type": "address"},
        ],
        "outputs": [{"name": "", "type": "uint256"}],
        "stateMutability": "view",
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
# Helper utilities
# ---------------------------------------------------------------------------


def _is_anvil_running() -> bool:
    """Try a JSON-RPC eth_chainId call to the local anvil fork.

    Returns True only if the call succeeds AND returns chainId 56 (BSC mainnet).
    Returns False on any network error, timeout, or unexpected response.
    """
    payload = json.dumps(
        {"jsonrpc": "2.0", "method": "eth_chainId", "params": [], "id": 1}
    ).encode()
    req = urllib.request.Request(
        FORK_RPC,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=2) as resp:
            body = json.loads(resp.read())
            chain_id = int(body["result"], 16)
            return chain_id == BSC_CHAIN_ID
    except Exception:
        return False


def _fund_address_with_usdt(w3: Web3, address: str, amount_human: int = 1000) -> None:
    """Fund *address* with USDT by impersonating the known whale and transferring."""
    amount_wei = amount_human * 10**18

    # Impersonate the whale so we can send from its account
    w3.provider.make_request("anvil_impersonateAccount", [USDT_WHALE])

    usdt_contract = w3.eth.contract(address=USDT, abi=ERC20_ABI)

    # Give the whale some BNB for gas first (it may be empty on the fork)
    w3.provider.make_request(
        "anvil_setBalance", [USDT_WHALE, hex(2 * 10**18)]
    )

    tx_hash = usdt_contract.functions.transfer(address, amount_wei).transact(
        {"from": USDT_WHALE, "gas": 100_000}
    )
    w3.eth.wait_for_transaction_receipt(tx_hash, timeout=30)

    w3.provider.make_request("anvil_stopImpersonatingAccount", [USDT_WHALE])


def _fund_bnb_gas(w3: Web3, address: str, amount_wei: int = 10**18) -> None:
    """Set the BNB balance of *address* on the fork via anvil_setBalance."""
    w3.provider.make_request("anvil_setBalance", [address, hex(amount_wei)])


# ---------------------------------------------------------------------------
# Pytest skip marker — evaluated at collection time
# ---------------------------------------------------------------------------

pytestmark = pytest.mark.skipif(
    not _is_anvil_running(),
    reason=(
        "anvil BSC fork not running at http://127.0.0.1:8546"
        " — run: scripts/anvil-fork.sh start"
    ),
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def w3():
    """Return a Web3 instance connected to the local anvil fork.

    Skips the entire module if the connection cannot be established.
    """
    web3 = Web3(Web3.HTTPProvider(FORK_RPC, request_kwargs={"timeout": 10}))
    web3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)  # BSC is POA
    if not web3.is_connected():
        pytest.skip("Cannot connect to anvil fork at " + FORK_RPC)
    return web3


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestForkSwapWBNBtoUSDT:
    """Integration tests exercising a real PancakeSwap V2 swap on a BSC mainnet fork."""

    def test_anvil_fork_is_bsc_mainnet(self, w3: Web3):
        """Fork should report chainId 56 (BSC mainnet)."""
        chain_id = w3.eth.chain_id
        assert chain_id == BSC_CHAIN_ID, (
            f"Expected chainId {BSC_CHAIN_ID} (BSC mainnet), got {chain_id}"
        )
        print(f"\nchainId: {chain_id} (BSC mainnet confirmed)")

    def test_impersonate_and_fund_usdt(self, w3: Web3):
        """Impersonate whale, transfer 100 USDT to TEST_ADDRESS, verify balance."""
        usdt_contract = w3.eth.contract(address=USDT, abi=ERC20_ABI)

        balance_before = usdt_contract.functions.balanceOf(TEST_ADDRESS).call()

        _fund_address_with_usdt(w3, TEST_ADDRESS, amount_human=100)

        balance_after = usdt_contract.functions.balanceOf(TEST_ADDRESS).call()

        assert balance_after > balance_before, (
            "USDT balance did not increase after whale transfer"
        )
        received = (balance_after - balance_before) / 10**18
        print(f"\nFunded TEST_ADDRESS with {received:.2f} USDT")
        print(f"New USDT balance: {balance_after / 10**18:.2f}")

    def test_approve_router(self, w3: Web3):
        """Impersonate TEST_ADDRESS, approve PancakeSwap router for 1000 USDT."""
        usdt_contract = w3.eth.contract(address=USDT, abi=ERC20_ABI)

        # Ensure TEST_ADDRESS has BNB for gas
        _fund_bnb_gas(w3, TEST_ADDRESS, amount_wei=2 * 10**18)

        # Fund USDT so the account exists and has something to approve
        _fund_address_with_usdt(w3, TEST_ADDRESS, amount_human=1000)

        approve_amount = 1000 * 10**18

        w3.provider.make_request("anvil_impersonateAccount", [TEST_ADDRESS])
        try:
            tx_hash = usdt_contract.functions.approve(
                PANCAKE_V2_ROUTER, approve_amount
            ).transact({"from": TEST_ADDRESS, "gas": 100_000})
            receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=30)
        finally:
            w3.provider.make_request("anvil_stopImpersonatingAccount", [TEST_ADDRESS])

        assert receipt["status"] == 1, (
            f"Approve tx failed: {receipt['transactionHash'].hex()}"
        )

        allowance = usdt_contract.functions.allowance(
            TEST_ADDRESS, PANCAKE_V2_ROUTER
        ).call()
        assert allowance >= approve_amount, (
            f"Allowance {allowance} < expected {approve_amount}"
        )
        print(f"\nApproval tx: {receipt['transactionHash'].hex()}")
        print(f"Allowance: {allowance / 10**18:.2f} USDT")

    def test_swap_usdt_to_wbnb(self, w3: Web3):
        """Full swap: 50 USDT -> WBNB via PancakeSwap V2 on the BSC fork.

        This is the key integration test — it proves the signal→approve→swap→receipt
        loop works end-to-end on real mainnet state with real liquidity.
        """
        usdt_contract = w3.eth.contract(address=USDT, abi=ERC20_ABI)
        wbnb_contract = w3.eth.contract(address=WBNB, abi=ERC20_ABI)
        router = w3.eth.contract(address=PANCAKE_V2_ROUTER, abi=PANCAKE_V2_ROUTER_ABI)

        swap_amount_usdt = 50 * 10**18  # 50 USDT in wei

        # Fund the test wallet
        _fund_bnb_gas(w3, TEST_ADDRESS, amount_wei=2 * 10**18)
        _fund_address_with_usdt(w3, TEST_ADDRESS, amount_human=100)

        usdt_before = usdt_contract.functions.balanceOf(TEST_ADDRESS).call()
        wbnb_before = wbnb_contract.functions.balanceOf(TEST_ADDRESS).call()

        # Get expected output from PancakeSwap — real mainnet liquidity
        amounts_out = router.functions.getAmountsOut(
            swap_amount_usdt, [USDT, WBNB]
        ).call()
        expected_wbnb = amounts_out[1]
        min_out = int(expected_wbnb * 0.99)  # 1% slippage tolerance

        deadline = int(time.time()) + 300  # 5 minutes from now

        # Impersonate the test wallet and execute the swap
        w3.provider.make_request("anvil_impersonateAccount", [TEST_ADDRESS])
        try:
            # Approve router
            usdt_contract.functions.approve(
                PANCAKE_V2_ROUTER, swap_amount_usdt
            ).transact({"from": TEST_ADDRESS, "gas": 100_000})

            # Execute swap
            tx_hash = router.functions.swapExactTokensForTokens(
                swap_amount_usdt,
                min_out,
                [USDT, WBNB],
                TEST_ADDRESS,
                deadline,
            ).transact({"from": TEST_ADDRESS, "gas": 300_000})

            receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=30)
        finally:
            w3.provider.make_request("anvil_stopImpersonatingAccount", [TEST_ADDRESS])

        usdt_after = usdt_contract.functions.balanceOf(TEST_ADDRESS).call()
        wbnb_after = wbnb_contract.functions.balanceOf(TEST_ADDRESS).call()

        # --- Assertions ---
        assert receipt["status"] == 1, (
            f"Swap tx failed: {receipt['transactionHash'].hex()}"
        )
        assert wbnb_after > wbnb_before, (
            f"WBNB balance did not increase after swap (before={wbnb_before}, after={wbnb_after})"
        )
        usdt_spent = usdt_before - usdt_after
        assert 49 * 10**18 <= usdt_spent <= 51 * 10**18, (
            f"USDT decrease unexpectedly large/small: {usdt_spent / 10**18:.4f} USDT"
        )

        wbnb_received = wbnb_after - wbnb_before
        print(
            f"\nSwapped {usdt_spent / 10**18:.2f} USDT"
            f" -> {wbnb_received / 10**18:.6f} WBNB"
            f" (receipt: {receipt['transactionHash'].hex()})"
        )

    @pytest.mark.slow
    def test_full_round_trip_usdt_wbnb_usdt(self, w3: Web3):
        """Round-trip: 100 USDT -> WBNB -> USDT.

        Verifies the full loop works twice in succession and that the net loss
        approximates PancakeSwap's 0.25% x 2 = ~0.5% fee.
        """
        usdt_contract = w3.eth.contract(address=USDT, abi=ERC20_ABI)
        wbnb_contract = w3.eth.contract(address=WBNB, abi=ERC20_ABI)
        router = w3.eth.contract(address=PANCAKE_V2_ROUTER, abi=PANCAKE_V2_ROUTER_ABI)

        initial_usdt = 200 * 10**18  # fund with 200, swap 100

        _fund_bnb_gas(w3, TEST_ADDRESS, amount_wei=5 * 10**18)
        _fund_address_with_usdt(w3, TEST_ADDRESS, amount_human=200)

        usdt_start = usdt_contract.functions.balanceOf(TEST_ADDRESS).call()

        deadline = int(time.time()) + 600

        # Snapshot WBNB balance before leg 1 so leg 2 only swaps what leg 1 acquired
        wbnb_before_leg1 = wbnb_contract.functions.balanceOf(TEST_ADDRESS).call()

        w3.provider.make_request("anvil_impersonateAccount", [TEST_ADDRESS])
        try:
            # --- Leg 1: 100 USDT -> WBNB ---
            swap1_in = 100 * 10**18
            amounts1 = router.functions.getAmountsOut(swap1_in, [USDT, WBNB]).call()
            min1 = int(amounts1[1] * 0.99)

            usdt_contract.functions.approve(
                PANCAKE_V2_ROUTER, swap1_in
            ).transact({"from": TEST_ADDRESS, "gas": 100_000})

            tx1 = router.functions.swapExactTokensForTokens(
                swap1_in, min1, [USDT, WBNB], TEST_ADDRESS, deadline
            ).transact({"from": TEST_ADDRESS, "gas": 300_000})
            r1 = w3.eth.wait_for_transaction_receipt(tx1, timeout=30)
            assert r1["status"] == 1, "Leg 1 (USDT->WBNB) failed"

            # --- Leg 2: only the WBNB acquired by leg 1 -> USDT ---
            # Read full balance then subtract pre-existing WBNB to avoid
            # converting leftover WBNB from earlier tests in the same run.
            wbnb_after_leg1 = wbnb_contract.functions.balanceOf(TEST_ADDRESS).call()
            wbnb_acquired = wbnb_after_leg1 - wbnb_before_leg1
            assert wbnb_acquired > 0, (
                f"Leg 1 produced no WBNB (before={wbnb_before_leg1}, after={wbnb_after_leg1})"
            )

            amounts2 = router.functions.getAmountsOut(
                wbnb_acquired, [WBNB, USDT]
            ).call()
            min2 = int(amounts2[1] * 0.99)

            # Approve only the delta amount for the router
            wbnb_contract.functions.approve(
                PANCAKE_V2_ROUTER, wbnb_acquired
            ).transact({"from": TEST_ADDRESS, "gas": 100_000})

            tx2 = router.functions.swapExactTokensForTokens(
                wbnb_acquired, min2, [WBNB, USDT], TEST_ADDRESS, deadline
            ).transact({"from": TEST_ADDRESS, "gas": 300_000})
            r2 = w3.eth.wait_for_transaction_receipt(tx2, timeout=30)
            assert r2["status"] == 1, "Leg 2 (WBNB->USDT) failed"

        finally:
            w3.provider.make_request("anvil_stopImpersonatingAccount", [TEST_ADDRESS])

        usdt_end = usdt_contract.functions.balanceOf(TEST_ADDRESS).call()

        # Net loss should be positive (we spent fees), and less than 3% (not a bug)
        net_loss_wei = usdt_start - usdt_end
        assert net_loss_wei > 0, (
            "Round-trip returned more USDT than started — unexpected arbitrage or mispricing"
        )

        net_loss_pct = net_loss_wei / usdt_start * 100
        assert net_loss_pct < 3.0, (
            f"Round-trip fee loss {net_loss_pct:.4f}% is unexpectedly high (>3%)"
        )

        print(
            f"\nRound-trip: {usdt_start / 10**18:.2f} USDT"
            f" -> WBNB -> {usdt_end / 10**18:.2f} USDT"
            f" (net loss: {net_loss_pct:.4f}% — fee ~0.5% expected)"
        )
        print(f"Leg 1 receipt: {r1['transactionHash'].hex()}")
        print(f"Leg 2 receipt: {r2['transactionHash'].hex()}")
