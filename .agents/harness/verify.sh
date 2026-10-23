#!/usr/bin/env bash
# Verificación única: lint + formato + tests. Falla en el primer error.
set -euo pipefail
cd "$(dirname "$0")/../.."
python -m pip install -q -e ".[dev]" 2>/dev/null || true
echo "▶ ruff check";  python -m ruff check src tests
echo "▶ ruff format"; python -m ruff format --check src tests
echo "▶ pytest";      python -m pytest -q
echo "✅ verify OK"
