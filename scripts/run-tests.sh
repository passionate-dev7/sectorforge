#!/usr/bin/env bash
# Per-package test runner (packages share tests/ basenames → run isolated).
set -u
cd "$(dirname "$0")/.."
PY=.venv/bin/pytest
fail=0
for p in packages/shared packages/aegis packages/polymath packages/agenthires packages/pulselead packages/crossflow packages/sectorforge packages/cascadeguard; do
  [ -d "$p" ] || continue
  if ls "$p"/tests/test_*.py >/dev/null 2>&1; then
    echo "── $p ──"
    $PY "$p" -q -p no:cacheprovider || fail=1
  fi
done
[ $fail -eq 0 ] && echo "ALL GREEN" || echo "SOME FAILED"
exit $fail
