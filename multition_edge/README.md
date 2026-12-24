# Multition Hospital On-Premise & OEM Hardware Edge Agent (`multition-edge`)

Turnkey offline clinical AI inference appliance designed for hospital LANs, radiology PACS nodes, portable ECG carts, glucometer gateways, and air-gapped clinics.

## Key Properties

- **Zero Outbound PHI**: Patient physiological data and HL7 FHIR R4 reports stay strictly inside the hospital LAN.
- **Fail-Closed Cryptographic Licensing**: Verifies HMAC-SHA256 `.json` license bundles, expiry dates, perpetual entitlements, and TPM/CPU hardware fingerprints completely offline.
- **Artifact SHA-256 Integrity**: Verifies local ONNX and JSON model artifacts before inference.
- **Zero-PHI Telemetry Queue**: Buffers aggregate inference counters in local SQLite (`edge_telemetry.sqlite3`) and syncs non-PHI heartbeats to `/api/v1/deployments/devices/heartbeat/` only when configured and online.

## What Answers a Request

A trained `model_bundle.json` answers only when one is present for the package (ECG and glycemic today). The bundled baselines are trained on synthetic data and are not clinically validated. In every other case fixed threshold rules answer: the response has `"demonstration": true` and the report says it must not be used for diagnosis, triage or treatment.

## CLI Usage

```bash
# 1. Obtain hardware fingerprint for license binding
python -m multition_edge fingerprint

# 2. Verify a downloaded license file offline
python -m multition_edge verify-license ./MHT-LIC-2026-OEMECG01.json --secret "$MULTITION_LICENSE_SIGNING_KEY"

# 3. Verify ONNX/JSON model artifact digest
python -m multition_edge verify-artifact ./ml_pipelines/artifacts/PKG-CARDIO-ECG-01/model.onnx --expected-sha256 "<hex>"

# 4. Serve local Hospital LAN REST + HL7 FHIR R4 API
python -m multition_edge serve --port 8090 --license-dir ./edge_licenses --artifact-dir ./ml_pipelines/artifacts
```

## Local Endpoints

- `GET /health`
- `GET /v1/license`
- `GET /v1/models`
- `POST /v1/inference`
- `GET /v1/inference/<job_id>/fhir`
- `POST /v1/sync`
