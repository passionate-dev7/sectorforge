"""
shared/x402.py — native x402 pay-per-request client (Python).

The x402 standard: a server returns HTTP 402 Payment Required with a
payment challenge in the `X-Payment-Challenge` header (or body). The
client signs/pays the challenge and retries with `X-Payment-Receipt`.

For CMC:
  URL: https://pro.coinmarketcap.com/x402/v3/cryptocurrency/quotes/latest
  Cost: $0.01 USDC per call on Base (chain ID 8453)
  Payment details are in the 402 response body (WWW-Authenticate style).

Since the full on-chain payment stack (viem + private key on Base) requires
wallet setup the user does later, this module:
  1. Sends the initial request.
  2. If 200: returns (response_json, None) — no payment needed (maybe API key path).
  3. If 402: parses the challenge, delegates signing to TWAK CLI x402 subcommand
     (`twak x402 request <url> --max-payment <atomic_units> --yes --json`),
     and returns (response_json, receipt).
  4. Returns the receipt dict for GlassBox to log.

The TWAK x402 path requires USDC on Base in the agent wallet. Until then,
callers should catch X402PaymentRequired and fall back to REST + API key.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
from typing import Any, Optional

import httpx

from .config import Settings

logger = logging.getLogger(__name__)

_NODE_BIN = "/Users/kamal/.nvm/versions/node/v23.10.0/bin"
# Maximum USDC atomic units per call (10000 = 0.01 USDC @ 6 decimals)
_DEFAULT_MAX_PAYMENT_ATOMIC = 10_000


class X402PaymentRequired(Exception):
    """Raised when a 402 response cannot be fulfilled (no wallet/funds)."""

    def __init__(self, url: str, challenge: dict) -> None:
        self.url = url
        self.challenge = challenge
        super().__init__(
            f"402 Payment Required for {url}. "
            "Ensure USDC on Base in your x402 wallet. "
            f"Challenge: {challenge}"
        )


class X402Client:
    """
    x402 pay-per-request client.

    Usage:
        client = X402Client(settings)
        resp, receipt = client.paid_get(
            "https://pro.coinmarketcap.com/x402/v3/cryptocurrency/quotes/latest",
            params={"symbol": "BTC,ETH"}
        )
        # receipt is None if payment was not required, else a dict with tx/id.
    """

    def __init__(
        self,
        settings: Settings,
        max_payment_atomic: int = _DEFAULT_MAX_PAYMENT_ATOMIC,
    ) -> None:
        self.settings = settings
        self.max_payment = max_payment_atomic
        self._http = httpx.Client(timeout=20.0)

    def paid_get(
        self,
        url: str,
        params: dict | None = None,
        headers: dict | None = None,
        max_payment: Optional[int] = None,
    ) -> tuple[Any, Optional[dict]]:
        """
        GET url, handling 402 challenge → pay → retry.
        Returns (parsed_response_body, receipt_or_None).

        If the endpoint returns 200 on the first try (API key path), receipt = None.
        If 402 and TWAK can pay: returns parsed body + receipt dict.
        If 402 and cannot pay: raises X402PaymentRequired.
        """
        mp = max_payment if max_payment is not None else self.max_payment
        req_headers = dict(headers or {})

        # First attempt — may succeed with API key header or no payment needed
        resp = self._http.get(url, params=params or {}, headers=req_headers)

        if resp.status_code == 200:
            return resp.json(), None

        if resp.status_code == 402:
            challenge = self._parse_challenge(resp)
            logger.info("402 received from %s — attempting TWAK x402 payment", url)

            # Delegate to TWAK CLI x402 subcommand
            receipt = self._pay_via_twak(url, mp, params)
            if receipt is None:
                raise X402PaymentRequired(url, challenge)

            # Retry the original request with x-payment-receipt header
            # (TWAK x402 request already does this internally and returns the body)
            return receipt.get("responseBody", receipt.get("data", {})), receipt

        resp.raise_for_status()
        return resp.json(), None

    def _parse_challenge(self, resp: httpx.Response) -> dict:
        """Extract payment challenge details from 402 response."""
        challenge: dict = {}
        try:
            body = resp.json()
            challenge = body if isinstance(body, dict) else {"raw": body}
        except Exception:
            pass
        # Also check WWW-Authenticate header
        www_auth = resp.headers.get("WWW-Authenticate", "")
        if www_auth:
            challenge["www_authenticate"] = www_auth
        return challenge

    def _pay_via_twak(
        self, url: str, max_payment: int, params: dict | None
    ) -> Optional[dict]:
        """
        Invoke `twak x402 request <url> --max-payment <atomic> --yes --json`.
        Returns parsed receipt dict, or None if TWAK fails (no wallet/funds).
        """
        env = os.environ.copy()
        env["PATH"] = f"{_NODE_BIN}:{env.get('PATH', '')}"
        env["FUNCNEST"] = "2"

        # Build URL with query params
        if params:
            from urllib.parse import urlencode
            full_url = f"{url}?{urlencode(params)}"
        else:
            full_url = url

        cmd = [
            "twak", "x402", "request", full_url,
            "--max-payment", str(max_payment),
            "--yes",
            "--json",
        ]

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
            )
            stdout = result.stdout.strip()
            if result.returncode == 0 and stdout:
                try:
                    return json.loads(stdout)
                except json.JSONDecodeError:
                    # Find last JSON blob in output
                    for line in reversed(stdout.splitlines()):
                        line = line.strip()
                        if line.startswith("{"):
                            try:
                                return json.loads(line)
                            except json.JSONDecodeError:
                                continue
            else:
                logger.warning(
                    "twak x402 request failed (exit %d): %s",
                    result.returncode,
                    result.stderr[:300],
                )
                return None
        except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
            logger.warning("twak x402 request error: %s", exc)
            return None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "X402Client":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
