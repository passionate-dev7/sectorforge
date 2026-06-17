"""
sectorforge/collect.py

Rolling history cache collector for SectorForge.

Appends one CMC category snapshot per day to a JSONL file, enabling
cross-sectional z-scores computed over real historical distributions
rather than single-point snapshots.

Usage:
  python -m sectorforge.collect
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

# ── Paths ─────────────────────────────────────────────────────────────────────

_BUILD_ENV = Path(__file__).parent.parent.parent.parent / ".env"

HISTORY_FILE = (
    Path(__file__).parent.parent / "data" / "history" / "category_snapshots.jsonl"
)
HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)


def _load_env(p: Path) -> None:
    if not p.exists():
        return
    with open(p) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip()
            v = v.strip()
            if v and len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
                v = v[1:-1]
            if k and k not in os.environ:
                os.environ[k] = v


# ── Snapshot persistence ──────────────────────────────────────────────────────


def append_snapshot(
    categories: list[dict],
    history_file: Path | None = None,
    today: str | None = None,
) -> bool:
    """
    Append today's categories snapshot to the history JSONL file.

    Idempotent: if today's date already exists in the file, does NOT append again.

    Args:
        categories: list of category dicts from get_categories()
        history_file: override path (for tests)
        today: override date string YYYY-MM-DD (for tests)

    Returns:
        True if appended, False if already had today's entry
    """
    path = history_file if history_file is not None else HISTORY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)

    date_str = today or date.today().isoformat()

    # Check if today already exists
    if path.exists():
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    if rec.get("date") == date_str:
                        log.info("Snapshot for %s already exists — skipping", date_str)
                        return False
                except json.JSONDecodeError:
                    continue

    record = {
        "date": date_str,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "categories": categories,
    }

    with open(path, "a") as f:
        f.write(json.dumps(record) + "\n")

    log.info("Appended snapshot for %s: %d categories", date_str, len(categories))
    return True


def load_history(
    history_file: Path | None = None,
    window_days: int = 90,
) -> list[dict]:
    """
    Load the last window_days records from the history JSONL.

    Returns list of records sorted ascending by date.
    """
    path = history_file if history_file is not None else HISTORY_FILE
    if not path.exists():
        return []

    records: list[dict] = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    # Sort by date ascending
    records.sort(key=lambda r: r.get("date", ""))

    # Keep last window_days
    return records[-window_days:] if len(records) > window_days else records


def compute_rolling_zscores(
    history_file: Path | None = None,
    window_days: int = 14,
) -> dict[str, dict]:
    """
    Compute rolling cross-sectional z-scores from historical snapshots.

    For each category, collects its market_cap_change values across the last
    window_days of history, then z-scores TODAY's value relative to its own
    historical distribution.

    Args:
        history_file: override path (for tests)
        window_days: rolling window size in days

    Returns:
        {category_name: {"roc_z_rolling": float, "breadth_z_rolling": float, "n_days": int}}
        Empty dict if < 2 days of history available.
    """
    records = load_history(history_file=history_file, window_days=window_days)

    if len(records) < 2:
        log.info("Not enough history for rolling z-scores (need >= 2 days, have %d)", len(records))
        return {}

    # Build per-category time-series of market_cap_change
    # {name: [market_cap_change values across days]}
    cat_roc_history: dict[str, list[float]] = {}
    cat_breadth_history: dict[str, list[float]] = {}

    for rec in records:
        for cat in rec.get("categories", []):
            name = str(cat.get("name", ""))
            if not name:
                continue
            roc = float(cat.get("market_cap_change", 0.0) or 0.0)
            avg_price = float(cat.get("avg_price_change", 0.0) or 0.0)
            # Breadth proxy: map avg_price_change to [0,1]
            breadth = min(max(0.5 + avg_price / 20.0, 0.0), 1.0)

            cat_roc_history.setdefault(name, []).append(roc)
            cat_breadth_history.setdefault(name, []).append(breadth)

    if not cat_roc_history:
        return {}

    # For each category, z-score the LATEST value relative to its own history
    result: dict[str, dict] = {}
    for name, roc_series in cat_roc_history.items():
        n = len(roc_series)
        if n < 2:
            continue
        arr = np.array(roc_series, dtype=float)
        mean = float(arr.mean())
        std = float(arr.std())
        latest_roc = roc_series[-1]
        roc_z = (latest_roc - mean) / std if std > 1e-9 else 0.0

        # Same for breadth
        brd_series = cat_breadth_history.get(name, [])
        brd_arr = np.array(brd_series, dtype=float)
        brd_mean = float(brd_arr.mean())
        brd_std = float(brd_arr.std())
        latest_brd = brd_series[-1] if brd_series else 0.5
        brd_z = (latest_brd - brd_mean) / brd_std if brd_std > 1e-9 else 0.0

        result[name] = {
            "roc_z_rolling": round(roc_z, 4),
            "breadth_z_rolling": round(brd_z, 4),
            "n_days": n,
        }

    log.info(
        "Rolling z-scores computed for %d categories over %d days of history",
        len(result),
        len(records),
    )
    return result


# ── CLI entrypoint ────────────────────────────────────────────────────────────


def collect_once() -> None:
    """
    Fetch live CMC categories and append today's snapshot to history.
    Called by the loop and by `python -m sectorforge.collect`.
    """
    _load_env(_BUILD_ENV)

    if not os.environ.get("CMC_API_KEY"):
        print("ERROR: CMC_API_KEY not set. Add it to build/.env")
        return

    from sectorforge.data.cmc_fetcher import get_categories

    today = date.today().isoformat()
    log.info("Collecting CMC category snapshot for %s...", today)
    categories = get_categories(limit=100)
    appended = append_snapshot(categories)

    if appended:
        print(f"Collected: {today}, {len(categories)} categories")
    else:
        print(f"Already collected: {today} (skipped)")


if __name__ == "__main__":
    import logging as _logging
    _logging.basicConfig(level=_logging.INFO, format="%(asctime)s %(message)s")
    collect_once()
