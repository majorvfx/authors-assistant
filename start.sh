#!/usr/bin/env bash
# Install (first run only) and start Author's Assistant on macOS or Linux.
# Usage: ./start.sh            open the editor in your browser
#        ./start.sh --update   reinstall after pulling a new version
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v espeak-ng >/dev/null 2>&1; then
  echo "Note: espeak-ng isn't installed. Install it first for the best pronunciation:"
  echo "  macOS:  brew install espeak-ng"
  echo "  Ubuntu: sudo apt install espeak-ng"
  echo
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv (a fast Python installer)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

if [ ! -x .venv/bin/authors-assistant ] || [ "${1:-}" = "--update" ]; then
  echo "Setting up Author's Assistant (the first run takes a few minutes)..."
  uv venv --allow-existing --python 3.12 .venv
  uv pip install --python .venv/bin/python -e .
  [ "${1:-}" = "--update" ] && shift
fi

exec .venv/bin/authors-assistant "$@"
