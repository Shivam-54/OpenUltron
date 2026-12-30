#!/bin/bash
set -euo pipefail
cd "$(cd "$(dirname "$0")" && pwd)"
export ULTRON_API_PORT=8010
export ULTRON_HUD_PORT=5180

if [[ ! -x ".venv/bin/python" ]]; then
  echo "OpenUltron is not installed here. Run the Stage 1 uv sync first."
  exit 1
fi
if ! command -v uv >/dev/null 2>&1; then
  echo "uv is required. Install it with: brew install uv"
  exit 1
fi

exec uv run python -m ultron.macos_launcher
