#!/bin/sh
# Entrypoint for the AIFlow image. `web` (default) serves HTTP on :8000,
# `worker` runs the Huey consumer. Both roles share /opt/aiflow/data.
set -e
cd /opt/aiflow

case "${1:-web}" in
  web)
    python manage.py makemigrations -v 0 \
        accounts connectors pipelines execution knowledge_base usage templates_library 2>/dev/null || true
    python manage.py migrate -v 0
    python manage.py seed_templates >/dev/null 2>&1 || true
    exec gunicorn config.wsgi:application \
        --bind 0.0.0.0:8000 --workers "${WEB_WORKERS:-3}" --worker-class gthread --threads "${WEB_THREADS:-4}" --timeout 180 \
        --access-logfile - --error-logfile -
    ;;
  worker)
    # web handles migrations; if the DB isn't ready yet, restart policy retries
    exec python manage.py run_huey
    ;;
  *)
    exec "$@"
    ;;
esac
