"""
python -m sectorforge.serve — launch SectorForge FastAPI rotation API on port 8765.

Usage:
  python -m sectorforge.serve
  python -m sectorforge.serve --port 8766 --host 127.0.0.1
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path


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


_BUILD_ENV = Path(__file__).parent.parent.parent.parent / ".env"
_load_env(_BUILD_ENV)


def main() -> None:
    import uvicorn
    from sectorforge.server import app

    parser = argparse.ArgumentParser(description="SectorForge Rotation API")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()

    print(f"[ SectorForge ] Rotation API starting on http://{args.host}:{args.port}")
    print("  GET /health   — liveness")
    print("  GET /spec     — latest StrategySpec")
    print("  GET /rotation — live sector rotation")
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level="info",
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
