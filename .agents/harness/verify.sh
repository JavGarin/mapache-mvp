#!/usr/bin/env bash
# Verificación única: lint + formato + tests. Falla en el primer error.
# Uso: bash .agents/harness/verify.sh   (local y CI)
set -euo pipefail
cd "$(dirname "$0")/../.."

PY="${PYTHON:-python}"
PATHS=(src tests scripts app.py)

# Instala solo si falta algo; si la instalación falla, el script falla.
if ! "$PY" -c "import mapache, pytest, ruff" 2>/dev/null; then
  echo "▶ pip install -e .[dev]"
  "$PY" -m pip install -q -e ".[dev]"
fi

# Archivos no versionados (ni ignorados) presentes en el repo.
untracked() { git ls-files --others --exclude-standard 2>/dev/null | sort; }

echo "▶ ruff check";  "$PY" -m ruff check "${PATHS[@]}"
echo "▶ ruff format"; "$PY" -m ruff format --check "${PATHS[@]}"

before=$(untracked)
echo "▶ pytest";      "$PY" -m pytest -q
leaked=$(comm -13 <(echo "$before") <(untracked))
if [[ -n "$leaked" ]]; then
  echo "❌ Los tests dejaron archivos en el repo (usar tmp_path):"
  echo "$leaked"
  exit 1
fi

echo "✅ verify OK"
