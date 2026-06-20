#!/usr/bin/env bash
# tenderly-fund.sh — Fund an address with tokens or BNB on a Tenderly Virtual TestNet
# chmod +x tenderly-fund.sh
#
# Uses Tenderly cheat RPCs instead of whale impersonation:
#   tenderly_setBalance        — set native BNB balance
#   tenderly_setErc20Balance   — set ERC-20 token balance (no whale needed)
#
# Usage:
#   tenderly-fund.sh <address> BNB <amount>
#   tenderly-fund.sh <address> USDT <amount>
#   tenderly-fund.sh <address> WBNB <amount>
#   tenderly-fund.sh <address> 0x<token_address> <amount>
#
# Examples:
#   tenderly-fund.sh 0x23D907... BNB 1
#   tenderly-fund.sh 0x23D907... USDT 1000
#   tenderly-fund.sh 0x23D907... WBNB 5
#
# Requires:
#   TENDERLY_RPC_URL in build/.env (Tenderly Virtual TestNet admin RPC)
set -euo pipefail

export PATH="$HOME/.foundry/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

ENV_FILE="/Users/kamal/Desktop/BNB/build/.env"
FORK_RPC=""

# ---------------------------------------------------------------------------
# Load TENDERLY_RPC_URL from .env
# ---------------------------------------------------------------------------
load_env() {
  if [[ ! -f "$ENV_FILE" ]]; then
    echo "[tenderly-fund] ERROR: .env not found at $ENV_FILE" >&2
    exit 1
  fi
  FORK_RPC="$(grep -E '^TENDERLY_RPC_URL=' "$ENV_FILE" | head -1 | awk -F= '{print $2}' | tr -d '[:space:]"'"'"')"
  if [[ -z "$FORK_RPC" ]]; then
    echo "[tenderly-fund] ERROR: TENDERLY_RPC_URL not set in $ENV_FILE" >&2
    echo "[tenderly-fund] Add TENDERLY_RPC_URL=<admin rpc> to build/.env" >&2
    echo "[tenderly-fund] Get it from: https://dashboard.tenderly.co -> Virtual TestNets -> RPC" >&2
    exit 1
  fi
  echo "[tenderly-fund] Using Tenderly RPC: ${FORK_RPC:0:60}..."
}

# ---------------------------------------------------------------------------
# Args
# ---------------------------------------------------------------------------
if [[ $# -ne 3 ]]; then
  echo "Usage: $0 <address> <token_symbol_or_address> <human_amount>" >&2
  exit 1
fi

ADDRESS="$1"
TOKEN="$2"
AMOUNT="$3"

load_env

# ---------------------------------------------------------------------------
# Token registry (BSC mainnet addresses — same as on the forked Tenderly VNet)
# ---------------------------------------------------------------------------
declare -A TOKEN_ADDR_MAP=(
  [WBNB]="0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c"
  [USDT]="0x55d398326f99059fF775485246999027B3197955"
  [USDC]="0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d"
  [FDUSD]="0xc5f0f7b66764F6ec8C8Dff7BA683102295E16409"
  [BUSD]="0xe9e7CEA3DedcA5984780Bafc599bD69ADd087D56"
  [CAKE]="0x0E09FaBB73Bd3Ade0a17ECC321fD13a19e81cE82"
)

declare -A TOKEN_DECIMALS_MAP=(
  [WBNB]="18"
  [USDT]="18"
  [USDC]="18"
  [FDUSD]="18"
  [BUSD]="18"
  [CAKE]="18"
)

# ---------------------------------------------------------------------------
# Helper: convert human amount to hex wei
# ---------------------------------------------------------------------------
to_hex_wei() {
  local amount="$1"
  local decimals="${2:-18}"
  python3 -c "import decimal; d=decimal.Decimal('$amount'); print(hex(int(d * 10**$decimals)))"
}

# ---------------------------------------------------------------------------
# Fund native BNB via tenderly_setBalance
# ---------------------------------------------------------------------------
fund_bnb() {
  local addr="$1"
  local amount="$2"
  local hex_amount
  hex_amount=$(to_hex_wei "$amount" 18)

  echo "[tenderly-fund] Setting BNB balance of $addr to $amount BNB ($hex_amount)"
  cast rpc --rpc-url "$FORK_RPC" tenderly_setBalance "$addr" "$hex_amount"
  echo "[tenderly-fund] Done."

  # Verify
  local bal_hex
  bal_hex=$(cast balance --rpc-url "$FORK_RPC" "$addr" 2>/dev/null || echo "0")
  echo "[tenderly-fund] Verified BNB balance: $bal_hex"
}

# ---------------------------------------------------------------------------
# Fund ERC-20 via tenderly_setErc20Balance (fallback: tenderly_addErc20Balance)
# ---------------------------------------------------------------------------
fund_erc20() {
  local addr="$1"
  local token_input="$2"
  local amount="$3"

  local token_addr=""
  local token_sym=""
  local decimals="18"

  local upper_token
  upper_token=$(echo "$token_input" | tr '[:lower:]' '[:upper:]')

  if [[ "$token_input" == 0x* ]] || [[ "$token_input" == 0X* ]]; then
    token_addr="$token_input"
    token_sym="$token_input"
    # Try to match known address for decimals
    for sym in "${!TOKEN_ADDR_MAP[@]}"; do
      local known_addr="${TOKEN_ADDR_MAP[$sym]}"
      if [[ "${known_addr,,}" == "${token_addr,,}" ]]; then
        token_sym="$sym"
        decimals="${TOKEN_DECIMALS_MAP[$sym]:-18}"
        break
      fi
    done
  elif [[ -n "${TOKEN_ADDR_MAP[$upper_token]:-}" ]]; then
    token_sym="$upper_token"
    token_addr="${TOKEN_ADDR_MAP[$upper_token]}"
    decimals="${TOKEN_DECIMALS_MAP[$upper_token]:-18}"
  else
    echo "[tenderly-fund] ERROR: Unknown token '$token_input'. Provide a 0x address or one of: ${!TOKEN_ADDR_MAP[*]}" >&2
    exit 1
  fi

  local hex_amount
  hex_amount=$(to_hex_wei "$amount" "$decimals")

  echo "[tenderly-fund] Setting $token_sym ($token_addr) balance of $addr to $amount ($hex_amount)"

  # Try primary Tenderly cheat RPC: tenderly_setErc20Balance(token, address, hexAmount)
  # CONFIRM: Tenderly Virtual TestNet docs list this as the canonical method.
  # tenderly_addErc20Balance is a documented fallback alias on some versions.
  local result
  if result=$(cast rpc --rpc-url "$FORK_RPC" tenderly_setErc20Balance "$token_addr" "$addr" "$hex_amount" 2>&1); then
    echo "[tenderly-fund] Done (tenderly_setErc20Balance)."
  else
    echo "[tenderly-fund] tenderly_setErc20Balance failed ($result), trying tenderly_addErc20Balance ..."
    cast rpc --rpc-url "$FORK_RPC" tenderly_addErc20Balance "$token_addr" "$addr" "$hex_amount"
    echo "[tenderly-fund] Done (tenderly_addErc20Balance)."
  fi

  # Verify via balanceOf
  local new_bal
  new_bal=$(cast call \
    --rpc-url "$FORK_RPC" \
    "$token_addr" \
    "balanceOf(address)(uint256)" \
    "$addr" 2>/dev/null || echo "unknown")
  echo "[tenderly-fund] Verified $token_sym balance of $addr: $new_bal (base units)"
  echo "[tenderly-fund] Done — funded $amount $token_sym to $addr"
}

# ---------------------------------------------------------------------------
# Main dispatch
# ---------------------------------------------------------------------------
TOKEN_UPPER=$(echo "$TOKEN" | tr '[:lower:]' '[:upper:]')

if [[ "$TOKEN_UPPER" == "BNB" ]]; then
  fund_bnb "$ADDRESS" "$AMOUNT"
else
  fund_erc20 "$ADDRESS" "$TOKEN" "$AMOUNT"
fi
