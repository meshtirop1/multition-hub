# syntax=docker/dockerfile:1.7
# Production-hardened multi-stage Dockerfile for Multition Health Tech
# Runs as non-root UID 10001 with Gunicorn, Celery, and AES-256-GCM recovery support.

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project


FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    DJANGO_DEBUG="false" \
    DJANGO_SETTINGS_MODULE="multition.settings"

# Minimal runtime OS deps: libpq + postgresql-client (for DB readiness/backups) + curl (for healthcheck)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libpq5 \
    postgresql-client \
    && rm -rf /var/lib/apt/lists/*

# Create dedicated unprivileged user & group
RUN groupadd --gid 10001 multition \
    && useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --create-home multition

WORKDIR /app

COPY --from=builder --chown=multition:multition /app/.venv /app/.venv
COPY --chown=multition:multition . .

RUN mkdir -p /app/staticfiles /app/media /app/backups /app/run \
    && chown -R multition:multition /app/staticfiles /app/media /app/backups /app/run \
    && chmod 0750 /app/backups \
    && chmod +x /app/docker/entrypoint.sh

USER multition

# Collect static assets into WhiteNoise directory during image build
RUN DJANGO_DEBUG=true python manage.py collectstatic --noinput

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/v1/health/ || exit 1

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["web"]
