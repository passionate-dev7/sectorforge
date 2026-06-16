"""
shared/logbook.py — append-only decision log for GlassBox transparency.

Every agent decision (signal, order, trade, risk-deny, drawdown snapshot)
is appended as a JSONL line to:
    domains/<domain>/metrics/decisions.jsonl

GlassBox (apps/glassbox) reads this file to render the transparency feed.
Schema is deterministic — no LLM in this path.

Also appends a human-readable Timeline line to:
    domains/<domain>/README.md  (## Timeline section)
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Root of the monorepo — walk up from this file
_HERE = Path(__file__).parent          # packages/shared/shared/
_BUILD_ROOT = _HERE.parent.parent.parent  # build/


def _domains_root() -> Path:
    """Locate build/domains/ — walk up to find it."""
    candidate = _BUILD_ROOT / "domains"
    if candidate.is_dir():
        return candidate
    # Fallback: search upward from cwd
    here = Path.cwd()
    for _ in range(5):
        p = here / "domains"
        if p.is_dir():
            return p
        here = here.parent
    raise FileNotFoundError(
        "domains/ directory not found. Run from build/ or a subdirectory."
    )


def _decisions_path(domain: str) -> Path:
    root = _domains_root()
    metrics_dir = root / domain / "metrics"
    metrics_dir.mkdir(parents=True, exist_ok=True)
    return metrics_dir / "decisions.jsonl"


def _readme_path(domain: str) -> Path:
    root = _domains_root()
    return root / domain / "README.md"


def log_decision(domain: str, decision: dict[str, Any]) -> None:
    """
    Append a decision record to domains/<domain>/metrics/decisions.jsonl.

    The decision dict should include:
        type: str      — "signal", "order", "trade", "risk_deny",
                         "drawdown_snapshot", "portfolio_snapshot"
        agent: str     — agent identifier
        timestamp: str — ISO8601 UTC (auto-added if absent)
        ... domain-specific fields ...

    GlassBox reads this to render the transparency dashboard.
    """
    if "timestamp" not in decision:
        decision = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **decision,
        }

    record = json.dumps(decision, default=str)
    path = _decisions_path(domain)

    try:
        with open(path, "a") as fh:
            fh.write(record + "\n")
    except OSError as exc:
        logger.error("logbook: failed to write to %s: %s", path, exc)
        return

    # Mirror a brief Timeline line to the domain README
    ts = decision.get("timestamp", "")[:19].replace("T", " ")
    dtype = decision.get("type", "event")
    summary = decision.get("summary", decision.get("reason", decision.get("action", "")))
    _append_timeline(domain, f"{ts} UTC | {dtype} | {summary}")


def _append_timeline(domain: str, line: str) -> None:
    """Append a line to ## Timeline in domains/<domain>/README.md."""
    readme = _readme_path(domain)
    if not readme.exists():
        logger.debug("logbook: README not found at %s — skipping timeline", readme)
        return

    content = readme.read_text()
    marker = "## Timeline"

    if marker in content:
        # Insert after the Timeline header, before the next ##
        idx = content.index(marker) + len(marker)
        content = content[:idx] + f"\n- {line}" + content[idx:]
    else:
        content += f"\n\n{marker}\n- {line}\n"

    try:
        readme.write_text(content)
    except OSError as exc:
        logger.error("logbook: failed to update timeline at %s: %s", readme, exc)


def read_decisions(domain: str, last_n: int = 100) -> list[dict]:
    """
    Read the last N decision records for a domain.
    Used by GlassBox backend to serve the transparency feed.
    """
    path = _decisions_path(domain)
    if not path.exists():
        return []
    lines = path.read_text().splitlines()
    result = []
    for line in lines[-last_n:]:
        line = line.strip()
        if not line:
            continue
        try:
            result.append(json.loads(line))
        except json.JSONDecodeError:
            logger.warning("logbook: invalid JSON line in %s: %s", path, line[:100])
    return result
