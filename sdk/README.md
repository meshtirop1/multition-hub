# Multition Health Tech Python SDK (`multition-sdk`)

Python client library for hospitals, digital health applications, diagnostic labs, and medical hardware OEMs integrating with Multition Health Tech clinical AI models.

## Features

- **Cloud Inference & HL7 FHIR R4**: Run ECG (`PKG-CARDIO-ECG-01`), Blood Sugar/CGM (`PKG-METABOLIC-CGM-01`), Chest X-Ray/Scan (`PKG-VISION-CXR-01`), and Multi-Factor Lab (`PKG-LAB-RISK-01`) analyses with scoped `X-Multition-Key` authentication.
- **Clinician-in-the-Loop Feedback**: Submit clinician disposition (`agreed`, `modified`, `overridden`) back to Multition safety governance.
- **Webhook Verification**: Constant-time HMAC-SHA256 verification of `X-Multition-Signature` headers with replay-window protection. Your webhook address must be a public `https://` address on port 443 or 8443 (for example `https://emr.hospital.example/multition/webhook/`). Redirects are not followed.
- **Offline License & Artifact Integrity**: Verify signed `.json` model license certificates with Multition's Ed25519 public key, and local model artifact SHA-256 checksums (`model_bundle.json` for the edge appliance), without internet connectivity.
- **OEM Hardware Heartbeats**: Report offline edge inference totals to `/api/v1/deployments/devices/heartbeat/`. A count that cannot be right, such as a negative one, raises `MultitionApiError`.

## Quickstart

```python
from multition_sdk import MultitionClient, verify_webhook_signature

client = MultitionClient(
    api_key="mht_test_YOUR_SECRET_KEY",
    base_url="https://api.multitionhealth.com",
)

# 1. List licensed models
catalog = client.list_models()

# 2. Run glycemic/CGM risk analysis and receive HL7 FHIR R4 DiagnosticReport
report = client.predict(
    package_code="PKG-METABOLIC-CGM-01",
    external_study_ref="ENC-2026-0091",
    payload={
        "unit": "mmol/L",
        "fasting_glucose_mmol": 7.2,
        "hba1c_pct": 7.6,
        "glucose_readings_24h": [3.5, 6.1, 11.8, 8.9, 5.4],
        "resting_hr_bpm": 88,
    },
    include_fhir=True,
)
print(report["risk_tier"], report["risk_score"])

# 3. Record clinician review
client.submit_feedback(
    job_id=report["job_id"],
    disposition="agreed",
    clinician_label="Dr. Amina Ochieng",
    notes="Confirmed nocturnal hypoglycemia excursion; adjusted evening dose.",
)
```

## Runs without a result

`risk_tier`, `risk_score` and `confidence_score` are `None` until the `status` is `completed`. This is so for a run sent with `run_async=True`, for a failed run and in the `inference.failed` webhook. `get_fhir_report()` and `submit_feedback()` then raise `MultitionApiError` with status `409`.

## Readings that cannot be used

A reading that is not a finite number, or that cannot be measured at all, is refused. `predict()` raises `MultitionApiError` with status `400`. Leave out a reading that was not measured, or send `None`: the report then names it in `report["clinical_report"]["readings_not_given"]` and its metric is `None`. `readings_not_scored` names readings that were sent but did not count, and `unknown_fields_count` is the number of fields with a name we do not know, such as a misspelled one. `readings_beyond_limits` says which readings are beyond an interim limit, and `readings_without_limit` names those for which the rules have none.

Always send `unit` (`"mg/dL"` or `"mmol/L"`) with glucose readings. A list of glucose readings is always refused without it, and so are a `fasting_glucose_mmol` above 35 without it and values that contradict it. `fasting_glucose_mgdl` is always mg/dL.

## Checking a License Offline

Use the public key shown beside your license download in the Partner Portal. It cannot be used to create a license.

```python
import json
import os

from multition_sdk import verify_offline_license

with open("MHT-LIC-2026-OEMECG01.json", encoding="utf-8") as fh:
    ok, reason = verify_offline_license(
        json.load(fh),
        os.environ["MULTITION_LICENSE_PUBLIC_KEY"],
        hardware_fingerprint="YOUR-DEVICE-FINGERPRINT",
    )
```

The only third-party dependency is `cryptography`, used for this check.

## Your data is not stored

Multition does not store the `payload` you send. `predict()` returns the readings (`metrics`, `measured`, FHIR `valueString`) once, so save the report on your side. `get_job()`, `get_fhir_report()`, webhooks and jobs sent with `run_async=True` return the result without them. If one of those jobs fails, submit it again.

> **Clinical Safety Notice**: No AI package is for sale yet. Hosted answers are demonstrations from fixed threshold rules, not a trained or validated model, and must not be used for diagnosis, triage or treatment. Live keys (`mht_live_`) get `403` on these packages; use a test key. Never transmit raw patient names, National IDs, or phone numbers in API payloads.
