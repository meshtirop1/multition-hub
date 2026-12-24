# Multition Hospital On-Premise & OEM Hardware Edge Agent (`multition-edge`)

Turnkey offline clinical AI inference appliance designed for hospital LANs, radiology PACS nodes, portable ECG carts, glucometer gateways, and air-gapped clinics.

## Key Properties

- **Zero Outbound PHI**: Patient physiological data and HL7 FHIR R4 reports stay strictly inside the hospital LAN.
- **Readings Are Not Stored**: The submitted readings are used to answer the request and are not written to disk or logs. See [What Is Stored](#what-is-stored).
- **Fail-Closed Cryptographic Licensing**: Verifies Ed25519-signed `.json` license bundles with Multition's public key, expiry dates, perpetual entitlements, and TPM/CPU hardware fingerprints completely offline.
- **Artifact SHA-256 Integrity**: Hashes the exact `model_bundle.json` bytes loaded into memory and compares that digest with `artifact_sha256` inside the verified, signed license. The edge runtime does not load or run `.onnx` files.
- **Offline Usage Queue**: Records runs in local SQLite (`edge_telemetry.sqlite3`) and sends device details and the number of runs to `/api/v1/deployments/devices/heartbeat/` only when configured and online.
- **Contact Within the Days of the License**: Refuses the analysis after too long without a sync, see [Staying in Contact](#staying-in-contact).

## What Answers a Request

The edge runtime decides whether a package's `model_bundle.json` is trusted before scoring; it does not run `.onnx` files. The bundled baselines are trained on synthetic data and are not clinically validated.

Weights from `model_bundle.json` are used (and `"demonstration": false` is returned) only when all three hold:
- The package uses a supported ML modality (ECG or glycemic today) with a valid `model_bundle.json` loaded.
- The SHA-256 of the exact `model_bundle.json` bytes loaded equals `artifact_sha256` inside a verified, signed license for that package.
- That license is a paid license (not `pilot_trial`), which Multition only signs for a validated package.

In every other case (no license, a `pilot_trial` license, a missing or mismatched `model_bundle.json` hash, the bundled synthetic baselines, or a rules-only package), unvalidated weights are never used to score the request. Fixed threshold rules answer instead, `"demonstration": true` is set, and the report says it is a demonstration from fixed threshold rules and must not be used for diagnosis, triage or treatment.

For a known package, the package decides the modality, so a payload field such as a DICOM `"modality": "CR"` is ignored rather than refused. `multimodal_risk` is supported the same way as on the hosted service. An unknown package code without a supported modality is refused with HTTP `400` instead of falling back to lab rules.

## Readings That Cannot Be Used

A reading that was sent but is not a finite number, or that lies outside what can be measured at all, is refused with HTTP `400`. The answer has `detail` and `fields`, the names of the readings at fault, and never repeats a value. Nothing is recorded, so the run is not counted. A request without any main reading is refused in the same way, and so is a body with `NaN` or `Infinity`.

Leave out a reading that was not measured, or send `null`. The rules then use a reference value, and the report names the reading in `clinical_report.readings_not_given`, in its summary and in the FHIR report. The saved FHIR result keeps those names too. Metrics that were not given are `null`.

The hosted service applies the same limits. They are listed in `docs/CLINICAL_AI_DISTRIBUTION_AND_LICENSING.md`, section 6. Always send `unit` (`mg/dL` or `mmol/L`) with glucose readings: a list of glucose readings is always refused without it, and so is a `fasting_glucose_mmol` above 35. In this package they are in `readings.py`, which must stay the same as `deployments/readings.py`.

A reading that was sent but does not count in the score is named in `clinical_report.readings_not_scored`, in the summary and in the FHIR report, saved result included. The edge rules do not score `ldl_mmol_l` and `hba1c_pct` (lab panel), `suspicious_nodule_mm` and `bmi` (unless they are beyond their limits), `pr_interval_ms`, or a fasting glucose within its limits when a glucose series is sent, so the hosted service can give a different score for the same request. When a trained `model_bundle.json` answers, the names are the readings that the model has no input for. Fields with an unknown name are counted in `clinical_report.unknown_fields_count`, and their names are never repeated.

A reading beyond one of the interim limits in `readings.py`, such as a systolic pressure of 90 mmHg or less, is never below the tier `elevated`, with trained weights too. The report names it in `clinical_report.readings_beyond_limits` and asks for a prompt review by a clinician. No clinician has confirmed these limits yet. Where the rules have no limit, such as for a very low HbA1c, `clinical_report.readings_without_limit` says so. When no rule reacts, the report says "No Limit Reached in These Rules", which does not mean that the person is well. See "What the rules do not judge" in `docs/CLINICAL_AI_DISTRIBUTION_AND_LICENSING.md`.

## What Is Stored

The answer to `POST /v1/inference` is complete and is sent once, so the calling system must keep it if it needs it. For each run the appliance saves a random job ID, package code, risk tier, latency, time, and a FHIR result with only the risk score, risk tier, confidence, the names of readings that were not given, not scored or have no limit in these rules, and the number of unknown fields. Which readings were beyond a limit is only in the immediate answer. `GET /v1/inference/<job_id>/fhir` returns that shorter result. Your `external_study_ref` is not saved either.

Earlier versions saved the full report. The first start of this version removes the readings and references from those rows and rewrites the database file. Usage counts are kept. It cannot clean backups, disk snapshots or other copies made before the update, so delete those yourself. If you go back to an earlier version, it saves full reports again and a later update does not clean them.

## CLI Usage

```bash
# 1. Obtain hardware fingerprint for license binding
python -m multition_edge fingerprint

# 2. Verify a downloaded license file offline
python -m multition_edge verify-license ./MHT-LIC-2026-OEMECG01.json --public-key "$MULTITION_LICENSE_PUBLIC_KEY"

# 3. Verify model_bundle.json SHA-256 digest
python -m multition_edge verify-artifact ./ml_pipelines/artifacts/PKG-CARDIO-ECG-01/model_bundle.json --expected-sha256 "<hex>"

# 4. Serve local Hospital LAN REST + HL7 FHIR R4 API (create the token once and keep it)
export MULTITION_EDGE_LOCAL_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python -m multition_edge serve --port 8090 --license-dir ./edge_licenses --artifact-dir ./ml_pipelines/artifacts
```

## Turning the Analysis On

The analysis of health readings is off unless `CLINICAL_ANALYSIS_ENABLED=true` is set, in `docker-compose.edge.yml` too. While it is off, `POST /v1/inference` gives `503` with a plain message and nothing is saved or counted. The other endpoints work. Turn it on only when the clinical owner has approved the rules, and restart the program afterwards.

## Staying in Contact

Each license, perpetual ones too, names the days that the appliance may run without contact (`offline_grace_days`). After that `POST /v1/inference` gives `403` and says why. Nothing syncs by itself, so call one of these regularly, for example every day:

```bash
curl -X POST -H "X-Edge-Token: $MULTITION_EDGE_LOCAL_TOKEN" http://127.0.0.1:8090/v1/sync
python -m multition_edge sync --cloud-url "$MULTITION_CLOUD_URL" --cloud-api-key "$MULTITION_CLOUD_API_KEY" --license-dir ./edge_licenses
```

A sync sends the number of runs and asks about each license. `licenses` in the answer has `valid` or the reason for each one. When Multition has revoked a license or quarantined the device, the analysis stays off until a later sync says otherwise, and `POST /v1/sync` gives `403` for a quarantined device. The command ends with code 2 unless every license is valid.

The clock must be right. An appliance refuses a clock that is set back, and a sync does not count when its clock is more than an hour wrong. The appliance keeps this in `edge_license_state.sqlite3`, beside the usage database. If that file is damaged, the analysis is refused until the next sync. A device that can never connect needs a license with enough days, up to 3650.

## Local Token

Set `MULTITION_EDGE_LOCAL_TOKEN` to a long random value. Callers send it as `X-Edge-Token` or as a bearer token on every request except `GET /health`. `docker-compose.edge.yml` needs it, and `serve` does not start with a missing or `change-me` token unless it listens only on this machine (`--host 127.0.0.1`).

## Public Key

Set `MULTITION_LICENSE_PUBLIC_KEY` (or pass `--public-key`) to the key shown beside your license download in the Partner Portal. It can only check licenses, not create them, so it is safe to store on the appliance. Without it every license is refused and `serve` does not start. Licenses in the old format are also refused: download the reissued file.

Requires the `cryptography` package, which the Docker image already includes.

## Local Endpoints

- `GET /health`
- `GET /v1/license`
- `GET /v1/models`
- `POST /v1/inference`
- `GET /v1/inference/<job_id>/fhir`
- `POST /v1/sync`
