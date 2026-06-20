#!/usr/bin/env bash
# fork-fund.sh — Fund an address with tokens or native BNB on a BSC fork
# chmod +x fork-fund.sh
#
# Auto-detects the fork backend from FORK_RPC:
#   - If FORK_RPC contains "tenderly" → uses Tenderly cheat RPCs
#     (tenderly_setBalance / tenderly_setErc20Balance) — no whale needed
#   - Otherwise → uses anvil impersonation / anvil_setBalance (local anvil)
#
# FORK_RPC can be overridden via the FORK_RPC environment variable:
#   FORK_RPC=$TENDERLY_RPC_URL scripts/fork-fund.sh 0x23D907... USDT 1000
#
# Usage:
#   fork-fund.sh <address> <token_symbol_or_address> <human_amount>
#
# Examples:
#   fork-fund.sh 0x23D907... USDT 1000
#   fork-fund.sh 0x23D907... WBNB 5
#   fork-fund.sh 0x23D907... BNB 1
#   fork-fund.sh 0x23D907... 0x55d398326f99059fF775485246999027B3197955 500
set -euo pipefail

export PATH="$HOME/.foundry/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

ENV_FILE="/Users/kamal/Desktop/BNB/build/.env"

# Resolve FORK_RPC: env override > TENDERLY_RPC_URL in .env > default local anvil
if [[ -z "${FORK_RPC:-}" ]]; then
  # Try TENDERLY_RPC_URL from .env first
  _TENDERLY_URL=""
  if [[ -f "$ENV_FILE" ]]; then
    _TENDERLY_URL="$(grep -E '^TENDERLY_RPC_URL=' "$ENV_FILE" | head -1 | awk -F= '{print $2}' | tr -d '[:space:]"'"'"')" || true
  fi
  if [[ -n "$_TENDERLY_URL" ]]; then
    FORK_RPC="$_TENDERLY_URL"
    echo "[fork-fund] Auto-detected Tenderly RPC from .env: ${FORK_RPC:0:60}..."
  else
    FORK_RPC="http://127.0.0.1:8546"
  fi
fi

# Detect whether we're talking to Tenderly or local anvil
IS_TENDERLY=false
if echo "$FORK_RPC" | grep -qi "tenderly"; then
  IS_TENDERLY=true
fi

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

# ---------------------------------------------------------------------------
# Token registry (BSC mainnet)
# symbol -> contract address
# ---------------------------------------------------------------------------
declare -A TOKEN_ADDR_MAP=(
  [WBNB]="0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c"
  [USDT]="0x55d398326f99059fF775485246999027B3197955"
  [USDC]="0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d"
  [FDUSD]="0xc5f0f7b66764F6ec8C8Dff7BA683102295E16409"
  [BUSD]="0xe9e7CEA3DedcA5984780Bafc599bD69ADd087D56"
  [CAKE]="0x0E09FaBB73Bd3Ade0a17ECC321fD13a19e81cE82"
)

# Whale holders for each token (large holders with known balances)
declare -A TOKEN_WHALE_MAP=(
  [WBNB]="0x36696169C63e42cd08ce11f5deeBbCeBae652050"
  [USDT]="0x8894E0a0c962CB723c1976a4421c95949bE2D4E3"
  [USDC]="0xF977814e90dA44bFA03b6295A0616a897441aceC"
  [FDUSD]="0xC882b111A75C0c657fC507C04FbFcD2cC984F071"
  [BUSD]="0x8894E0a0c962CB723c1976a4421c95949bE2D4E3"
  [CAKE]="0x877b8e1eb3B4c975671Cd4A7Cd7eaA9fFD2D3bba"
)

# BSC: USDT, USDC, FDUSD, BUSD, WBNB all use 18 decimals; CAKE also 18
declare -A TOKEN_DECIMALS_MAP=(
  [WBNB]="18"
  [USDT]="18"
  [USDC]="18"
  [FDUSD]="18"
  [BUSD]="18"
  [CAKE]="18"
)

FALLBACK_WHALE="0x8894E0a0c962CB723c1976a4421c95949bE2D4E3"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
to_wei() {
  # Convert human amount to integer wei given decimals
  local amount="$1"
  local decimals="${2:-18}"
  python3 -c "import decimal; d=decimal.Decimal('$amount'); print(int(d * 10**$decimals))"
}

to_hex_wei() {
  local amount="$1"
  python3 -c "import decimal; d=decimal.Decimal('$amount'); print(hex(int(d * 10**18)))"
}

ensure_gas() {
  # Ensure the address has at least 0.1 BNB for gas
  local addr="$1"
  local min_hex="0x16345785D8A0000"  # 0.1 BNB in hex
  local current_hex
  current_hex=$(cast balance --rpc-url "$FORK_RPC" "$addr" 2>/dev/null | tr -d '[:space:]' || echo "0")
  # Convert current balance to decimal for comparison
  local current_dec
  current_dec=$(python3 -c "print(int('$current_hex', 16) if '$current_hex'.startswith('0x') else int('$current_hex'))" 2>/dev/null || echo "0")
  local min_dec
  min_dec=$(python3 -c "print(int('$min_hex', 16))")

  if [[ "$current_dec" -lt "$min_dec" ]]; then
    echo "[fork-fund] Topping up gas for $addr to 0.1 BNB ..."
    if $IS_TENDERLY; then
      cast rpc --rpc-url "$FORK_RPC" tenderly_setBalance "$addr" "$min_hex" > /dev/null
    else
      cast rpc --rpc-url "$FORK_RPC" anvil_setBalance "$addr" "$min_hex" > /dev/null
    fi
    echo "[fork-fund] Gas set."
  else
    echo "[fork-fund] $addr already has sufficient gas (>= 0.1 BNB)."
  fi
}

# ---------------------------------------------------------------------------
# Native BNB funding
# ---------------------------------------------------------------------------
fund_bnb() {
  local addr="$1"
  local amount="$2"
  local amount_hex
  amount_hex=$(to_hex_wei "$amount")

  echo "[fork-fund] Setting native BNB balance of $addr to $amount BNB ($amount_hex) ..."
  if $IS_TENDERLY; then
    # Tenderly Virtual TestNet: use tenderly_setBalance cheat RPC
    cast rpc --rpc-url "$FORK_RPC" tenderly_setBalance "$addr" "$amount_hex"
  else
    cast rpc --rpc-url "$FORK_RPC" anvil_setBalance "$addr" "$amount_hex" > /dev/null
  fi
  echo "[fork-fund] Done."

  local bal
  bal=$(cast balance --rpc-url "$FORK_RPC" "$addr")
  echo "[fork-fund] New BNB balance: $bal wei"
}

# ---------------------------------------------------------------------------
# ERC-20 funding via whale impersonation
# ---------------------------------------------------------------------------
fund_erc20() {
  local addr="$1"
  local token_input="$2"
  local amount="$3"

  # Resolve token address and symbol
  local token_addr=""
  local token_sym=""
  local whale=""
  local decimals="18"

  local upper_token
  upper_token=$(echo "$token_input" | tr '[:lower:]' '[:upper:]')

  if [[ "$token_input" == 0x* ]] || [[ "$token_input" == 0X* ]]; then
    # Raw address provided — use it directly, look up whale by address if known
    token_addr="$token_input"
    token_sym="UNKNOWN"
    whale="$FALLBACK_WHALE"
    # Try to match a known address to get better whale
    for sym in "${!TOKEN_ADDR_MAP[@]}"; do
      local known_addr="${TOKEN_ADDR_MAP[$sym]}"
      if [[ "${known_addr,,}" == "${token_addr,,}" ]]; then
        token_sym="$sym"
        whale="${TOKEN_WHALE_MAP[$sym]:-$FALLBACK_WHALE}"
        decimals="${TOKEN_DECIMALS_MAP[$sym]:-18}"
        break
      fi
    done
  elif [[ -n "${TOKEN_ADDR_MAP[$upper_token]:-}" ]]; then
    token_sym="$upper_token"
    token_addr="${TOKEN_ADDR_MAP[$upper_token]}"
    whale="${TOKEN_WHALE_MAP[$upper_token]:-$FALLBACK_WHALE}"
    decimals="${TOKEN_DECIMALS_MAP[$upper_token]:-18}"
  else
    echo "[fork-fund] ERROR: Unknown token '$token_input'. Provide a 0x address or one of: ${!TOKEN_ADDR_MAP[*]}" >&2
    exit 1
  fi

  local amount_wei
  amount_wei=$(to_wei "$amount" "$decimals")
  local hex_amount
  hex_amount=$(python3 -c "print(hex($amount_wei))")

  echo "[fork-fund] Funding $addr with $amount $token_sym ($token_addr)"
  echo "[fork-fund] Amount in base units: $amount_wei (decimals=$decimals)"

  if $IS_TENDERLY; then
    # Tenderly Virtual TestNet: use cheat RPCs — no whale needed
    # CONFIRM: tenderly_setErc20Balance is the canonical method per Tenderly Virtual TestNet docs
    echo "[fork-fund] Using Tenderly cheat RPC (no whale impersonation needed)"
    local result
    if result=$(cast rpc --rpc-url "$FORK_RPC" tenderly_setErc20Balance "$token_addr" "$addr" "$hex_amount" 2>&1); then
      echo "[fork-fund] Done (tenderly_setErc20Balance)."
    else
      echo "[fork-fund] tenderly_setErc20Balance failed ($result), trying tenderly_addErc20Balance ..."
      cast rpc --rpc-url "$FORK_RPC" tenderly_addErc20Balance "$token_addr" "$addr" "$hex_amount"
      echo "[fork-fund] Done (tenderly_addErc20Balance)."
    fi
  else
    # Local anvil: whale impersonation path
    echo "[fork-fund] Using whale: $whale"

    # 1. Ensure target address has gas
    ensure_gas "$addr"

    # 2. Impersonate the whale
    echo "[fork-fund] Impersonating whale ..."
    cast rpc --rpc-url "$FORK_RPC" anvil_impersonateAccount "$whale" > /dev/null

    # 3. Give whale BNB for gas (1 BNB)
    echo "[fork-fund] Funding whale gas ..."
    cast rpc --rpc-url "$FORK_RPC" anvil_setBalance "$whale" "0x56BC75E2D63100000" > /dev/null

    # 4. Transfer tokens from whale to target
    echo "[fork-fund] Transferring $amount_wei units of $token_addr from whale to $addr ..."
    cast send \
      --rpc-url "$FORK_RPC" \
      --from "$whale" \
      --unlocked \
      "$token_addr" \
      "transfer(address,uint256)" \
      "$addr" \
      "$amount_wei"

    # 5. Stop impersonation
    echo "[fork-fund] Stopping impersonation ..."
    cast rpc --rpc-url "$FORK_RPC" anvil_stopImpersonatingAccount "$whale" > /dev/null
  fi

  # 6. Verify balance
  local new_bal
  new_bal=$(cast call \
    --rpc-url "$FORK_RPC" \
    "$token_addr" \
    "balanceOf(address)(uint256)" \
    "$addr")
  echo "[fork-fund] New $token_sym balance of $addr: $new_bal (base units)"
  echo "[fork-fund] Done — funded $amount $token_sym to $addr"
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
