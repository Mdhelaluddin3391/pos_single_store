#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt
.venv/bin/pyinstaller --clean --noconfirm exidash_pos.spec
echo "Built single-file portable Linux app: $(pwd)/dist/ExiDash-Store-POS-Portable"
