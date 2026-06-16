"""
shared/twak.py — Trust Wallet Agent Kit (TWAK) CLI wrapper.

All trade execution in BNB Hack Track 1 MUST go through `twak swap`.
This module is the ONLY execution path; no direct router calls.

TWAK CLI version verified: 0.19.1
Quote path: twak swap <amt> <SELL> <BUY> --chain bsc --quote-only --json
Swap path:  twak swap <amt> <SELL> <BUY> --chain bsc [--slippage <pct>] --json

ENV VAR MAPPING: .env uses TW_ACCESS_ID / TW_HMAC_SECRET.
config.py maps them to TWAK_ACCESS_ID / TWAK_HMAC_SECRET before any
subprocess call. This module does NOT re-do the mapping — callers must
call config.load_env() before constructing TwakExecutor.

Known error handling:
- 403 / Amber code 13 "internal server error": retry up to 3× with backoff.
- quote-only returns immediately without a wallet password.
- live swap needs TWAK_WALLET_PASSWORD (added by user later).
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from .config import Settings

logger = logging.getLogger(__name__)


class TwakPlanRestrictionError(RuntimeError):
    """Raised when TWAK returns a 403 plan-restriction after all retries.

    This is a fatal configuration error (wrong plan/subscription), not a transient
    network error. Callers should stop the loop rather than silently continue.
    """


class TwakAmberError(RuntimeError):
    """Raised when TWAK Amber returns code-13 after all retries.

    This is a transient infrastructure outage, NOT a plan restriction.
    Callers should log a warning and skip the current trade (not halt the loop).
    """

# Node binary path — resolved dynamically; falls back to known nvm path
_NODE_BIN_FALLBACK = "/Users/kamal/.nvm/versions/node/v23.10.0/bin"
# Allow override via env var (e.g. NODE_BIN=/usr/local/bin in CI)
_NODE_BIN = os.environ.get("NODE_BIN", _NODE_BIN_FALLBACK)

TWAK_MAX_RETRIES = 3
TWAK_RETRY_BACKOFF = [2.0, 5.0, 10.0]  # seconds


@dataclass
class Quote:
    sell_symbol: str
    buy_symbol: str
    sell_amount: Decimal
    buy_amount: Decimal
    price: Decimal          # buy per sell
    provider: str
    slippage: float
    gas_estimate: str
    chain: str
    raw: dict = field(default_factory=dict)


@dataclass
class SwapResult:
    tx_hash: Optional[str]
    sell_symbol: str
    buy_symbol: str
    sell_amount: Decimal
    buy_amount: Decimal
    provider: str
    chain: str
    dry_run: bool
    raw: dict = field(default_factory=dict)


@dataclass
class TxResult:
    tx_hash: Optional[str]
    success: bool
    raw: dict = field(default_factory=dict)


def _twak_env() -> dict[str, str]:
    """Build subprocess env with TWAK_* vars and correct PATH."""
    env = os.environ.copy()
    env["PATH"] = f"{_NODE_BIN}:{env.get('PATH', '')}"
    env["FUNCNEST"] = "2"
    return env


def _find_twak() -> str:
    """Locate the twak binary."""
    env = _twak_env()
    path = shutil.which("twak", path=env.get("PATH"))
    if path:
        return path
    # Explicit common install locations
    for candidate in [
        f"{_NODE_BIN}/twak",
        "/usr/local/bin/twak",
        os.path.expanduser("~/.nvm/versions/node/v23.10.0/bin/twak"),
    ]:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise FileNotFoundError(
        "twak CLI not found. Install: npm install -g @trustwallet/cli"
    )


def _run_twak(
    args: list[str],
    timeout: int = 30,
    env: Optional[dict[str, str]] = None,
) -> dict:
    """
    Run a twak command, return parsed JSON output.
    Retries on 403 / Amber code 13 errors with backoff.

    Args:
        args:    CLI arguments (without the leading "twak" binary name).
        timeout: Subprocess timeout in seconds.
        env:     Subprocess environment dict. Defaults to _twak_env() (inherits
                 current process env + correct PATH). Pass a custom env to
                 override HOME for profile support.
    """
    twak = _find_twak()
    cmd = [twak] + args + ["--json"]
    if env is None:
        env = _twak_env()

    last_exc: Exception | None = None
    for attempt in range(TWAK_MAX_RETRIES):
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
            )
            stdout = result.stdout.strip()
            stderr = result.stderr.strip()

            # Try parsing stdout as JSON
            if stdout:
                try:
                    data = json.loads(stdout)
                except json.JSONDecodeError:
                    # Some twak commands print log lines before JSON
                    # Find the last JSON object/array in stdout
                    for line in reversed(stdout.splitlines()):
                        line = line.strip()
                        if line.startswith(("{", "[")):
                            try:
                                data = json.loads(line)
                                break
                            except json.JSONDecodeError:
                                continue
                    else:
                        raise ValueError(
                            f"twak returned non-JSON stdout: {stdout[:300]}"
                        )
                # Check for Amber / code-13 error
                if isinstance(data, dict):
                    code = data.get("code") or data.get("error_code")
                    if code == 13 or (isinstance(code, str) and "13" in code):
                        logger.warning(
                            "TWAK Amber code-13 (attempt %d/%d) — retrying",
                            attempt + 1, TWAK_MAX_RETRIES,
                        )
                        time.sleep(TWAK_RETRY_BACKOFF[min(attempt, len(TWAK_RETRY_BACKOFF) - 1)])
                        continue
                return data

            # Non-zero exit with stderr
            if result.returncode != 0:
                err_text = stderr or stdout or "unknown error"
                # 403 is a plan restriction — NOT retryable, raise immediately as typed error
                if "403" in err_text or "forbidden" in err_text.lower():
                    raise TwakPlanRestrictionError(
                        f"TWAK 403 Forbidden — plan restriction, not retryable. "
                        f"Check TWAK plan tier. Detail: {err_text[:200]}"
                    )
                raise RuntimeError(f"twak exited {result.returncode}: {err_text[:400]}")

            return {}

        except subprocess.TimeoutExpired as exc:
            logger.warning("twak timeout (attempt %d): %s", attempt + 1, exc)
            last_exc = exc
            time.sleep(TWAK_RETRY_BACKOFF[min(attempt, len(TWAK_RETRY_BACKOFF) - 1)])

    # If we exhausted retries on code-13 (Amber outage), raise TwakAmberError
    # so callers can distinguish transient Amber failures from fatal plan restrictions.
    raise TwakAmberError(
        f"twak Amber (code-13) failed after {TWAK_MAX_RETRIES} attempts. "
        f"Transient infrastructure outage — skip this trade and retry next cycle."
    )


class TwakExecutor:
    """
    Wraps the TWAK CLI for price lookups, swap quotes, and live execution.

    dry_run=True  → `--quote-only` (no signing, works without wallet password)
    dry_run=False → live swap (requires TWAK_WALLET_PASSWORD set by user)

    Profile support:
        TwakExecutor(settings, profile="main") sets HOME=/Users/kamal/twak-profiles/main
        for every subprocess so the TWAK CLI reads that profile's credentials.json +
        wallet.json.  Per-profile wallet password from TWAK_WALLET_PASSWORD_<PROFILE>
        (e.g. TWAK_WALLET_PASSWORD_MAIN).

        Profiles: main → AEGIS, sk → Polymath, aarav → AgentHires.
        None (default) = use the ambient HOME (backward-compatible).
    """

    # Known profile → expected dir mapping (informational; not validated at runtime).
    _PROFILE_DIRS = {
        "main": "/Users/kamal/twak-profiles/main",
        "sk": "/Users/kamal/twak-profiles/sk",
        "aarav": "/Users/kamal/twak-profiles/aarav",
    }

    def __init__(self, settings: Settings, profile: Optional[str] = None) -> None:
        self.settings = settings
        self.profile = profile  # None = no override

        # Ensure TWAK auth env vars are set for subprocess
        os.environ.setdefault("TWAK_ACCESS_ID", settings.twak_access_id)
        os.environ.setdefault("TWAK_HMAC_SECRET", settings.twak_secret)
        if settings.twak_config_path:
            os.environ.setdefault("TWAK_CONFIG_PATH", settings.twak_config_path)

        if profile:
            # Validate known profile
            if profile not in self._PROFILE_DIRS:
                logger.warning(
                    "TwakExecutor: unknown profile %r — HOME override still applied", profile
                )
            pw_var = f"TWAK_WALLET_PASSWORD_{profile.upper()}"
            if os.environ.get(pw_var):
                # Expose as TWAK_WALLET_PASSWORD for the subprocess (profile-scoped)
                os.environ[pw_var]  # access to confirm it exists
            logger.info(
                "TwakExecutor: using profile=%r → HOME=%s",
                profile, self._PROFILE_DIRS.get(profile, f"/Users/kamal/twak-profiles/{profile}"),
            )

    def _env(self) -> dict[str, str]:
        """
        Build the subprocess environment.
        Overrides HOME when a profile is set so the TWAK CLI reads
        ~/.twak/ relative to the profile directory.
        """
        env = _twak_env()  # copies os.environ + sets PATH / FUNCNEST
        if self.profile:
            profile_home = f"/Users/kamal/twak-profiles/{self.profile}"
            env["HOME"] = profile_home
            # Inject per-profile wallet password as TWAK_WALLET_PASSWORD
            pw_var = f"TWAK_WALLET_PASSWORD_{self.profile.upper()}"
            pw = os.environ.get(pw_var) or self.settings.__dict__.get(
                f"twak_wallet_password_{self.profile.lower()}", ""
            )
            if pw:
                env["TWAK_WALLET_PASSWORD"] = pw
        return env

    def _run(self, args: list[str], timeout: int = 30) -> dict:
        """Run a twak subcommand using this executor's profile env."""
        return _run_twak(args, timeout=timeout, env=self._env())

    def price(self, symbol: str, chain: str = "bsc") -> Decimal:
        """
        Fetch live price of a token symbol.
        Uses: twak price <SYM> --chain bsc --json
        """
        data = self._run(["price", symbol.upper(), "--chain", chain])
        # twak price returns: { symbol, price, currency, chain, ... }
        raw_price = (
            data.get("price")
            or data.get("usdPrice")
            or data.get("usd")
        )
        if raw_price is None:
            raise ValueError(
                f"twak price did not return a price field. Response: {data}"
            )
        return Decimal(str(raw_price))

    def quote(
        self,
        sell: str,
        buy: str,
        amount: Decimal | float | str,
        slippage: float = 1.0,
    ) -> Quote:
        """
        Get a swap quote (quote-only, no signing).
        Uses: twak swap <amt> <SELL> <BUY> --chain bsc --quote-only --json
        """
        data = self._run([
            "swap", str(amount), sell.upper(), buy.upper(),
            "--chain", "bsc",
            "--slippage", str(slippage),
            "--quote-only",
        ])

        # TWAK 0.19.1 returns: {input, output, minReceived, provider, priceImpact}
        # where "output" is like "0.001710 BNB" — parse the numeric part.
        def _parse_token_amount(raw_val: str | None, fallback: object = "0") -> Decimal:
            """Parse '0.001710 BNB' or '0.001710' → Decimal('0.001710')."""
            if raw_val is None:
                return Decimal(str(fallback))
            parts = str(raw_val).strip().split()
            try:
                return Decimal(parts[0])
            except Exception:
                return Decimal(str(fallback))

        def _parse_symbol(raw_val: str | None, fallback: str) -> str:
            """Parse '0.001710 BNB' → 'BNB', or use fallback."""
            if raw_val is None:
                return fallback.upper()
            parts = str(raw_val).strip().split()
            if len(parts) >= 2:
                return parts[1].upper()
            return fallback.upper()

        # Normalised field extraction supporting both old and new TWAK response shapes
        sell_amt = _parse_token_amount(
            data.get("fromAmount") or data.get("input"), amount
        )
        buy_amt = _parse_token_amount(
            data.get("toAmount") or data.get("output"), 0
        )
        sell_sym = (
            data.get("fromToken")
            or _parse_symbol(data.get("input"), sell)
        ).upper() if data.get("fromToken") else _parse_symbol(data.get("input"), sell)
        buy_sym = (
            data.get("toToken")
            or _parse_symbol(data.get("output"), buy)
        ).upper() if data.get("toToken") else _parse_symbol(data.get("output"), buy)

        price = buy_amt / sell_amt if sell_amt > 0 else Decimal("0")

        return Quote(
            sell_symbol=sell_sym,
            buy_symbol=buy_sym,
            sell_amount=sell_amt,
            buy_amount=buy_amt,
            price=price,
            provider=data.get("provider", "unknown"),
            slippage=float(data.get("slippage", slippage)),
            gas_estimate=str(data.get("gasEstimate", data.get("gas", ""))),
            chain=data.get("chain", "bsc"),
            raw=data,
        )

    def swap(
        self,
        sell: str,
        buy: str,
        amount: Decimal | float | str,
        slippage: float = 1.0,
        dry_run: bool = True,
    ) -> SwapResult:
        """
        Execute a swap.
        dry_run=True  → quote-only (PAPER path, works now)
        dry_run=False → live swap (needs TWAK_WALLET_PASSWORD, user adds later)

        This is the ONLY valid trade execution path for Track 1.
        """
        if dry_run:
            # Paper path — quote only, log intent but never broadcast
            q = self.quote(sell, buy, amount, slippage)
            logger.info(
                "[DRY RUN] Would swap %s %s → %s %s via %s",
                amount, sell.upper(), q.buy_amount, buy.upper(), q.provider,
            )
            return SwapResult(
                tx_hash=None,
                sell_symbol=q.sell_symbol,
                buy_symbol=q.buy_symbol,
                sell_amount=q.sell_amount,
                buy_amount=q.buy_amount,
                provider=q.provider,
                chain=q.chain,
                dry_run=True,
                raw=q.raw,
            )
        else:
            # Live path — requires wallet password in keychain or TWAK_WALLET_PASSWORD
            env = self._env()
            if not env.get("TWAK_WALLET_PASSWORD"):
                logger.warning(
                    "TWAK_WALLET_PASSWORD not set — live swap may fail. "
                    "Set TWAK_WALLET_PASSWORD in .env or add to OS keychain."
                )
            data = _run_twak([
                "swap", str(amount), sell.upper(), buy.upper(),
                "--chain", "bsc",
                "--slippage", str(slippage),
            ], env=env)
            tx_hash = data.get("txHash") or data.get("transactionHash") or data.get("hash")
            return SwapResult(
                tx_hash=tx_hash,
                sell_symbol=data.get("fromToken", sell).upper(),
                buy_symbol=data.get("toToken", buy).upper(),
                sell_amount=Decimal(str(data.get("fromAmount", amount))),
                buy_amount=Decimal(str(data.get("toAmount", 0))),
                provider=data.get("provider", "unknown"),
                chain=data.get("chain", "bsc"),
                dry_run=False,
                raw=data,
            )

    def compete_register(self) -> TxResult:
        """
        Register agent for the competition.
        Uses: twak compete register --json
        Target contract: 0x212c61B9B72C95d95BF29CF032F5E5635629Aed5

        Idempotent per compete.md. Must be called before June 21 13:00 UTC.
        """
        data = self._run(["compete", "register"], timeout=60)
        tx_hash = (
            data.get("txHash")
            or data.get("transactionHash")
            or data.get("hash")
        )
        return TxResult(
            tx_hash=tx_hash,
            success=bool(tx_hash or data.get("registered") or data.get("success")),
            raw=data,
        )

    def compete_status(self) -> dict:
        """Check competition status (open, deadline, registered)."""
        return self._run(["compete", "status"])

    def compete_autonomous(self) -> TxResult:
        """
        Activate autonomous mode for the competition agent.
        Uses: twak compete --autonomous --json

        Signals to the TWAK protocol that this agent operates autonomously.
        Call once after registration. Idempotent.
        """
        data = self._run(["compete", "--autonomous"], timeout=60)
        tx_hash = (
            data.get("txHash")
            or data.get("transactionHash")
            or data.get("hash")
        )
        return TxResult(
            tx_hash=tx_hash,
            success=bool(tx_hash or data.get("activated") or data.get("success")),
            raw=data,
        )

    def erc8004_register(self) -> TxResult:
        """
        Register agent as an ERC-8004 autonomous agent on BSC.
        Uses: twak erc8004 register --json

        ERC-8004 is the on-chain agent identity standard. Registration
        creates a verifiable on-chain proof that this agent is autonomous.
        Call from preflight alongside compete_register.
        """
        data = self._run(["erc8004", "register"], timeout=60)
        tx_hash = (
            data.get("txHash")
            or data.get("transactionHash")
            or data.get("hash")
        )
        return TxResult(
            tx_hash=tx_hash,
            success=bool(tx_hash or data.get("registered") or data.get("success")),
            raw=data,
        )

    def portfolio(self) -> dict:
        """
        Return current wallet balances on BSC.
        Uses: twak balance --chain bsc --address <wallet> --json

        Requires agent_wallet_address in Settings.
        Falls back gracefully if no wallet address configured.
        """
        wallet = self.settings.agent_wallet_address
        if not wallet:
            logger.warning("portfolio(): AGENT_WALLET_ADDRESS not set")
            return {"error": "AGENT_WALLET_ADDRESS not configured", "balances": []}
        data = self._run(["balance", "--chain", "bsc", "--address", wallet])
        return data
