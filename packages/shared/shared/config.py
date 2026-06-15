"""
shared/config.py — load .env and expose typed Settings.

Maps TW_ACCESS_ID → TWAK_ACCESS_ID and TW_HMAC_SECRET → TWAK_HMAC_SECRET
before any subprocess call so the TWAK CLI picks them up.
Never logs secret values.
"""
from __future__ import annotations

import os
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional


def _load_dotenv(dotenv_path: Path) -> None:
    """Minimal dotenv loader — no deps beyond stdlib."""
    if not dotenv_path.exists():
        return
    with open(dotenv_path) as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip()
            # Strip optional surrounding quotes
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            else:
                # Strip an unquoted inline comment ("ADDR=0x..  # note" → "0x..").
                # Only when there's whitespace before the '#', so '#'-containing
                # values without a leading space are preserved.
                hash_idx = val.find(" #")
                if hash_idx != -1:
                    val = val[:hash_idx].rstrip()
            if key and key not in os.environ:
                os.environ[key] = val


def _find_dotenv() -> Path:
    """Walk up from cwd to locate build/.env."""
    here = Path.cwd()
    for candidate in [here, here.parent, here.parent.parent, here.parent.parent.parent]:
        p = candidate / ".env"
        if p.exists():
            return p
    # Absolute fallback to the known build dir
    return Path("/Users/kamal/Desktop/BNB/build/.env")


@dataclass
class Settings:
    cmc_api_key: str
    twak_access_id: str
    twak_secret: str
    # optional: direct path to twak credentials file
    twak_config_path: Optional[str]
    bsc_rpc_url: str
    agent_wallet_address: str
    # x402
    x402_wallet_address: Optional[str]
    x402_network: Optional[str]
    # extras surfaced to agent packages
    bsc_chain_id: int
    megafuel_paymaster_url: Optional[str]
    # Per-profile wallet passwords (set in build/.env; optional for paper mode).
    # TWAK_WALLET_PASSWORD_MAIN → aegis/main profile
    # TWAK_WALLET_PASSWORD_SK   → polymath/sk profile
    # TWAK_WALLET_PASSWORD_AARAV → agenthires/aarav profile
    twak_wallet_password_main: Optional[str] = None
    twak_wallet_password_sk: Optional[str] = None
    twak_wallet_password_aarav: Optional[str] = None


def load_env(
    dotenv_path: Optional[str | Path] = None, require_live: bool = False
) -> Settings:
    """
    Load build/.env, validate required vars, inject TWAK_* mapping,
    return a typed Settings.  Fails loud (ValueError) listing every
    missing var — never logs values.

    Paper mode (default) requires only CMC_API_KEY. Pass require_live=True
    for live trading, which additionally requires the TWAK creds + wallet.
    """
    path = Path(dotenv_path) if dotenv_path else _find_dotenv()
    _load_dotenv(path)

    # ── TW_* → TWAK_* mapping (CLI uses TWAK_*, .env uses TW_*) ─────────
    if "TW_ACCESS_ID" in os.environ and "TWAK_ACCESS_ID" not in os.environ:
        os.environ["TWAK_ACCESS_ID"] = os.environ["TW_ACCESS_ID"]
    if "TW_HMAC_SECRET" in os.environ and "TWAK_HMAC_SECRET" not in os.environ:
        os.environ["TWAK_HMAC_SECRET"] = os.environ["TW_HMAC_SECRET"]

    # ── Required vars ────────────────────────────────────────────────────
    # Paper mode needs only the CMC key. Live trading additionally needs the
    # TWAK creds + wallet (those endpoints/signing aren't touched in paper).
    REQUIRED = {
        "CMC_API_KEY": "CoinMarketCap Pro API key",
    }
    if require_live:
        REQUIRED.update({
            "TWAK_ACCESS_ID": "Trust Wallet Agent Kit access ID (set TW_ACCESS_ID or TWAK_ACCESS_ID)",
            "TWAK_HMAC_SECRET": "Trust Wallet HMAC secret (set TW_HMAC_SECRET or TWAK_HMAC_SECRET)",
            "AGENT_WALLET_ADDRESS": "Your BSC agent wallet address",
        })
    missing: list[str] = []
    for var, desc in REQUIRED.items():
        if not os.environ.get(var):
            missing.append(f"  {var}  ({desc})")
    if missing:
        raise ValueError(
            "Missing required env vars — add them to build/.env:\n" + "\n".join(missing)
        )

    return Settings(
        cmc_api_key=os.environ["CMC_API_KEY"],
        twak_access_id=os.environ.get("TWAK_ACCESS_ID", ""),
        twak_secret=os.environ.get("TWAK_HMAC_SECRET", ""),
        twak_config_path=os.environ.get("TWAK_CONFIG_PATH"),
        bsc_rpc_url=os.environ.get(
            "BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org"
        ),
        agent_wallet_address=os.environ.get("AGENT_WALLET_ADDRESS", ""),
        x402_wallet_address=os.environ.get("X402_WALLET_ADDRESS"),
        x402_network=os.environ.get("X402_NETWORK", "base"),
        bsc_chain_id=int(os.environ.get("BSC_CHAIN_ID", "56")),
        megafuel_paymaster_url=os.environ.get("MEGAFUEL_PAYMASTER_URL"),
        # Per-profile wallet passwords — optional; never logged.
        twak_wallet_password_main=os.environ.get("TWAK_WALLET_PASSWORD_MAIN") or None,
        twak_wallet_password_sk=os.environ.get("TWAK_WALLET_PASSWORD_SK") or None,
        twak_wallet_password_aarav=os.environ.get("TWAK_WALLET_PASSWORD_AARAV") or None,
    )
