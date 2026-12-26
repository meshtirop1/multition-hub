#!/usr/bin/env sh
set -eu

ROLE="${1:-web}"

case "${ROLE}" in
  web|celery_*|migrate)
    echo "[multition] Checking the production settings..."
    python manage.py check --deploy --tag security
    ;;
esac

if [ -n "${POSTGRES_HOST:-}" ]; then
  echo "[multition] Waiting for PostgreSQL at ${POSTGRES_HOST}:${POSTGRES_PORT:-5432}..."
  until pg_isready -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT:-5432}" -U "${POSTGRES_USER:-multition}" >/dev/null 2>&1; do
    sleep 1
  done
  echo "[multition] PostgreSQL is ready."
fi

if [ "${RUN_MIGRATIONS:-false}" = "true" ] || [ "${ROLE}" = "migrate" ]; then
  echo "[multition] Applying database migrations..."
  python manage.py migrate --noinput
  echo "[multition] Running Django deployment check..."
  python manage.py check
  if [ "${ROLE}" = "migrate" ]; then
    exit 0
  fi
fi

case "${ROLE}" in
  web)
    echo "[multition] Starting Gunicorn WSGI server..."
    exec gunicorn multition.wsgi:application \
      --bind 0.0.0.0:8000 \
      --workers "${GUNICORN_WORKERS:-3}" \
      --threads "${GUNICORN_THREADS:-2}" \
      --worker-tmp-dir /dev/shm \
      --timeout 60 \
      --graceful-timeout 30 \
      --max-requests 1000 \
      --max-requests-jitter 100 \
      --access-logfile - \
      --error-logfile -
    ;;
  celery_worker)
    QUEUES="${CELERY_WORKER_QUEUES:-default,security,recovery,research,publishing_verify,publishing_pdf}"
    echo "[multition] Starting Celery worker (queues: ${QUEUES})..."
    exec celery -A multition worker \
      -Q "${QUEUES}" \
      --loglevel="${CELERY_LOG_LEVEL:-info}" \
      --concurrency="${CELERY_CONCURRENCY:-2}" \
      --max-tasks-per-child=200
    ;;
  celery_webhooks)
    echo "[multition] Starting Celery webhook worker (queue: webhooks)..."
    exec celery -A multition worker \
      -Q webhooks \
      --loglevel="${CELERY_LOG_LEVEL:-info}" \
      --concurrency="${CELERY_WEBHOOK_CONCURRENCY:-4}" \
      --max-tasks-per-child=200
    ;;
  celery_beat)
    echo "[multition] Starting Celery Beat scheduler..."
    exec celery -A multition beat \
      --loglevel="${CELERY_LOG_LEVEL:-info}" \
      --schedule=/app/run/celerybeat-schedule
    ;;
  *)
    exec "$@"
    ;;
esac
