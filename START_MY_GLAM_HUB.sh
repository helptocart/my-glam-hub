#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "Starting My.Glam.Hub Control Dashboard..."
if command -v xdg-open >/dev/null 2>&1; then
  (sleep 1 && xdg-open "http://localhost:8000" >/dev/null 2>&1) &
elif command -v open >/dev/null 2>&1; then
  (sleep 1 && open "http://localhost:8000" >/dev/null 2>&1) &
fi
python3 dashboard.py --lan
