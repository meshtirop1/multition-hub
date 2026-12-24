# syntax=docker/dockerfile:1.7
# Turnkey Offline Hospital On-Premise & OEM Medical Hardware Edge Appliance
# Zero outbound PHI, non-root execution, fail-closed cryptographic license verification.

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MULTITION_EDGE_HOST="0.0.0.0" \
    MULTITION_EDGE_PORT="8090" \
    MULTITION_EDGE_LICENSE_DIR="/etc/multition/licenses" \
    MULTITION_EDGE_ARTIFACT_DIR="/etc/multition/artifacts" \
    MULTITION_EDGE_TELEMETRY_DB="/var/lib/multition/edge_telemetry.sqlite3"

RUN groupadd --gid 10002 multition-edge \
    && useradd --uid 10002 --gid 10002 --shell /usr/sbin/nologin --create-home multition-edge

# Checks the Ed25519 signature on license files
RUN pip install --no-cache-dir "cryptography>=50.0.2"

WORKDIR /app
COPY multition_edge /app/multition_edge

RUN mkdir -p /etc/multition/licenses /etc/multition/artifacts /var/lib/multition \
    && chown -R multition-edge:multition-edge /etc/multition /var/lib/multition /app

USER multition-edge

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=3)" || exit 1

ENTRYPOINT ["python", "-m", "multition_edge"]
CMD ["serve"]
