#!/usr/bin/env bash
# Run from a development checkout with requirements-platform.txt installed.
# A configured PostgreSQL host must be disposable. Django creates a test database.
set -euo pipefail
cd "$(dirname "$0")/.."
export ALERTS_DEV=1 SEND_ENABLED=0
unset RESEND_API_KEY WEBHOOK_SECRET GMAIL_APP_PASSWORD REDIS_URL
testdir=$(mktemp -d)
trap 'rm -rf "$testdir"' EXIT
export LOCAL_DATABASE="$testdir/alerts.sqlite3"
npm --prefix ui ci --ignore-scripts --no-audit --no-fund
npm --prefix ui run build
test -s assets/app.js && test -s assets/app.css && test -s assets/pdf.worker.mjs
python manage.py check
python manage.py makemigrations --check --dry-run
PGHOST='' python manage.py test alerts
if [[ -n "${PGHOST:-}" ]]; then
  python manage.py test alerts
fi
