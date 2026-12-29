#!/usr/bin/env bash
# Launch CutList Optimizer TUI. Pass --demo, --load FILE.json, etc.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
    python3 -m venv .venv
    .venv/bin/pip install --quiet -e .
fi

exec .venv/bin/python -m cutlist "$@"
