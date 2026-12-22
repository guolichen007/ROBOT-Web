#!/usr/bin/env bash
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

echo "[1/3] Checking Python lint (ruff) on staged/changed files..."
PY_FILES=$(git diff --cached --name-only --diff-filter=ACMR -- 'apps/api/*.py' 'apps/api/**/*.py' 'services/*.py' 'services/**/*.py' || true)
if [ -n "$PY_FILES" ]; then
  ruff check --ignore E501 $PY_FILES
else
  echo "  (no staged Python files)"
fi

echo "[2/3] Checking Web TypeScript (vue-tsc)..."
WEB_FILES=$(git diff --cached --name-only --diff-filter=ACMR -- 'apps/web/src/*.ts' 'apps/web/src/**/*.ts' 'apps/web/src/**/*.vue' || true)
if [ -n "$WEB_FILES" ]; then
  (cd apps/web && npx vue-tsc -b --pretty false)
else
  echo "  (no staged Web TS/Vue files)"
fi

echo "[3/3] Checking conflict markers..."
git diff --cached --check

echo "All pre-commit checks passed."
