#!/usr/bin/env bash
# Every automated check a release needs, in one go. Stops at the first failure.
# Usage: scripts/release_check.sh      (see docs/RELEASE.md for the manual part)
set -euo pipefail
cd "$(dirname "$0")/.."
PATH="$PWD/.venv/bin:$PATH"
export AIFLOW_SKIP_DOTENV=1

step() { printf '\n==> %s\n' "$1"; }

step "Nothing uncommitted"
test -z "$(git status --porcelain)" || { git status --short; exit 1; }

step "Lint, layering, shell syntax"
ruff check .
lint-imports >/dev/null || { lint-imports; exit 1; }
for script in deploy/*.sh scripts/*.sh; do bash -n "$script"; done

step "Migrations are committed"
python manage.py makemigrations --check --dry-run

step "API schema has no warnings"
python manage.py spectacular --validate --fail-on-warn --file /dev/null

step "Tests with coverage"
python -m pytest -q --cov --cov-report=

step "Browser journeys"
python -m pytest -q -m e2e --tracing=retain-on-failure

step "Production settings"
DEBUG=false TASKS_EAGER=false BEHIND_PROXY=true ALLOWED_HOSTS=example.test \
    SECRET_KEY=release-check-0123456789abcdefghijklmnopqrstuvwxyz0123456789 \
    CREDENTIAL_ENCRYPTION_KEY=release-check-only \
    python manage.py check --deploy --fail-level WARNING

step "Known vulnerabilities in dependencies"
pip-audit -r requirements.txt --progress-spinner off

printf '\nAll automated checks passed. Continue with the manual part of docs/RELEASE.md.\n'
