"""
Tests for validated trained model gating, artifact verification, request validation,
local token handling, and telemetry indexing on the standalone edge appliance.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib import error as urllib_error
from urllib import request as urllib_request

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.test import SimpleTestCase

from multition.testing import EdgeAnalysisOn
from multition_edge.engine import (
    CLINICAL_SAFETY_NOTICE,
    DEMONSTRATION_NOTICE,
    DEMONSTRATION_REF,
    LocalModelRuntime,
    TRAINED_ENGINE,
    UnsupportedModalityError,
)
from multition_edge.license_guard import EdgeLicenseGuard, LICENSE_SCHEMA, canonical_json
from multition_edge.server import EdgeServerConfig, create_edge_server
from multition_edge.telemetry import OfflineTelemetryQueue

HW_FP = 'TPM2-EDGE-VALIDATED-TEST-01'
SAMPLE_ECG_BUNDLE = {
    'schema': 'multition-ml-bundle-v1',
    'package_code': 'PKG-CARDIO-ECG-01',
    'model_id': 'cardioai-ecg-validated',
    'version': '2.0.0',
    'feature_names': [
        'heart_rate_bpm',
        'rr_cv_pct',
        'pr_interval_ms',
        'qrs_duration_ms',
        'qtc_ms',
        'abs_st_deviation_mm',
    ],
    'feature_means': [80.0, 8.0, 160.0, 90.0, 420.0, 0.2],
    'feature_stds': [20.0, 5.0, 25.0, 15.0, 30.0, 0.5],
    'weights': [0.5, 0.4, 0.2, 0.3, 0.3, 0.6],
    'bias': 0.1,
    'calibration_temperature': 1.0,
}
SAMPLE_ECG_PAYLOAD = {
    'heart_rate_bpm': 126,
    'qtc_ms': 488,
    'st_deviation_mm': 1.3,
    'rr_intervals_ms': [440, 620, 450, 690],
}


def sign_license_bundle(
    private_key: Ed25519PrivateKey,
    *,
    package_code: str = 'PKG-CARDIO-ECG-01',
    license_type: str = 'buy_perpetual',
    artifact_sha256: str = '',
    model_ref: str = 'cardioai-ecg v2.0.0',
    hardware_binding: str = HW_FP,
    expires_at: str = 'PERPETUAL',
    issued_at: str = '',
) -> dict:
    """A license for 30 days without contact, issued now unless ``issued_at`` says otherwise."""
    claims = {
        'schema': LICENSE_SCHEMA,
        'license_key': f'MHT-LIC-TEST-{package_code}',
        'client_code': 'CLI-EDGE-TEST',
        'organization': 'Test Hospital',
        'delivery_mode': 'on_prem_appliance',
        'license_type': license_type,
        'package_code': package_code,
        'model_ref': model_ref,
        'artifact_format': 'json_bundle',
        'artifact_sha256': artifact_sha256,
        'hardware_binding': hardware_binding,
        'max_devices': 1,
        'offline_grace_days': 30,
        'issued_at': issued_at or datetime.now(timezone.utc).isoformat(),
        'expires_at': expires_at,
    }
    signature_hex = private_key.sign(canonical_json(claims).encode('utf-8')).hex()
    return {
        'certificate': claims,
        'signature_alg': 'Ed25519',
        'signature_hex': signature_hex,
        'status': 'active',
    }


class EdgeValidatedModelTests(EdgeAnalysisOn, SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.artifact_dir = self.folder / 'artifacts'
        self.license_dir = self.folder / 'licenses'
        self.db_path = self.folder / 'edge.sqlite3'
        self.artifact_dir.mkdir()
        self.license_dir.mkdir()

        self.private_key = Ed25519PrivateKey.generate()
        self.public_key_hex = self.private_key.public_key().public_bytes_raw().hex()

    def write_bundle(self, package_code: str = 'PKG-CARDIO-ECG-01', data: dict | None = None) -> tuple[Path, str]:
        pkg_dir = self.artifact_dir / package_code
        pkg_dir.mkdir(parents=True, exist_ok=True)
        payload = dict(SAMPLE_ECG_BUNDLE if data is None else data)
        payload['package_code'] = package_code
        raw = json.dumps(payload, indent=2, sort_keys=True).encode('utf-8')
        path = pkg_dir / 'model_bundle.json'
        path.write_bytes(raw)
        return path, hashlib.sha256(raw).hexdigest()

    def make_guard(self, *bundles: dict) -> EdgeLicenseGuard:
        guard = EdgeLicenseGuard(
            public_key=self.public_key_hex,
            hardware_fingerprint=HW_FP,
            artifact_dir=self.artifact_dir,
        )
        for idx, bundle in enumerate(bundles):
            lic_path = self.license_dir / f'lic-{idx}.json'
            lic_path.write_text(json.dumps(bundle), encoding='utf-8')
            status = guard.load_license_file(lic_path)
            self.assertTrue(status.valid, status.reason)
        return guard

    @contextlib.contextmanager
    def serving(
        self,
        *,
        guard: EdgeLicenseGuard,
        runtime: LocalModelRuntime,
        local_token: str = '',
    ):
        telemetry = OfflineTelemetryQueue(self.db_path)
        config = EdgeServerConfig(
            device_id='EDGE-TEST-01',
            hardware_fingerprint=HW_FP,
            license_guard=guard,
            runtime=runtime,
            telemetry=telemetry,
            local_token=local_token,
        )
        server = create_edge_server('127.0.0.1', 0, config)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_address[1]}', telemetry
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def post_raw(self, url: str, raw: bytes, headers: dict[str, str] | None = None) -> tuple[int, dict]:
        req_headers = {'Content-Type': 'application/json', **(headers or {})}
        req = urllib_request.Request(url, data=raw, headers=req_headers, method='POST')
        try:
            with urllib_request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8'))
        except urllib_error.HTTPError as exc:
            body = json.loads(exc.read().decode('utf-8'))
            exc.close()
            return exc.code, body

    def get_json(self, url: str, headers: dict[str, str] | None = None) -> tuple[int, dict]:
        req = urllib_request.Request(url, headers=headers or {}, method='GET')
        try:
            with urllib_request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8'))
        except urllib_error.HTTPError as exc:
            body = json.loads(exc.read().decode('utf-8'))
            exc.close()
            return exc.code, body

    def assert_demonstration(self, result: dict) -> None:
        self.assertTrue(result['demonstration'])
        report = result['clinical_report']
        self.assertEqual(report['model_reference'], DEMONSTRATION_REF)
        self.assertEqual(report['safety_disclaimer'], DEMONSTRATION_NOTICE)
        self.assertTrue(report['summary'].startswith('DEMONSTRATION ONLY: '))
        fhir = result['fhir_diagnostic_report']
        self.assertTrue(fhir['conclusion'].startswith('DEMONSTRATION ONLY: '))
        self.assertEqual(fhir['extension'][0]['valueString'], DEMONSTRATION_NOTICE)
        conf_obs = next(obs for obs in fhir['contained'] if obs['id'] == 'obs-confidence')
        self.assertIn('Demonstration confidence', conf_obs['code']['text'])

    def test_matching_paid_licence_gives_a_real_result(self):
        _, bundle_sha = self.write_bundle('PKG-CARDIO-ECG-01')
        future_expiry = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()

        for lic_type in ('buy_perpetual', 'rent_subscription', 'oem_embedded'):
            with self.subTest(license_type=lic_type):
                expires = 'PERPETUAL' if lic_type == 'buy_perpetual' else future_expiry
                signed = sign_license_bundle(
                    self.private_key,
                    package_code='PKG-CARDIO-ECG-01',
                    license_type=lic_type,
                    artifact_sha256=bundle_sha,
                    model_ref='cardioai-ecg v2.0.0',
                    expires_at=expires,
                )
                guard = self.make_guard(signed)
                runtime = LocalModelRuntime(artifact_dir=self.artifact_dir)

                direct = runtime.run_inference(
                    package_code='PKG-CARDIO-ECG-01',
                    payload=SAMPLE_ECG_PAYLOAD,
                    license_status=guard.authorize_package('PKG-CARDIO-ECG-01'),
                )
                self.assertFalse(direct['demonstration'])
                self.assertEqual(direct['inference_engine'], TRAINED_ENGINE)
                self.assertEqual(direct['clinical_report']['model_reference'], 'cardioai-ecg v2.0.0')
                self.assertEqual(direct['clinical_report']['safety_disclaimer'], CLINICAL_SAFETY_NOTICE)
                self.assertFalse(direct['clinical_report']['summary'].startswith('DEMONSTRATION ONLY: '))

                with self.serving(guard=guard, runtime=runtime) as (base, _):
                    code, body = self.post_raw(
                        f'{base}/v1/inference',
                        json.dumps({'package_code': 'PKG-CARDIO-ECG-01', 'payload': SAMPLE_ECG_PAYLOAD}).encode('utf-8'),
                    )
                    self.assertEqual(code, 201)
                    self.assertFalse(body['demonstration'])
                    self.assertEqual(body['inference_engine'], TRAINED_ENGINE)
                    self.assertEqual(body['clinical_report']['model_reference'], 'cardioai-ecg v2.0.0')
                    self.assertEqual(body['clinical_report']['safety_disclaimer'], CLINICAL_SAFETY_NOTICE)
                    conf_obs = next(
                        obs for obs in body['fhir_diagnostic_report']['contained'] if obs['id'] == 'obs-confidence'
                    )
                    self.assertEqual(conf_obs['code']['text'], 'Model Confidence')

                    fhir_code, saved_fhir = self.get_json(f"{base}{body['fhir_url']}")
                    self.assertEqual(fhir_code, 200)
                    self.assertFalse(saved_fhir['conclusion'].startswith('DEMONSTRATION ONLY: '))

    def test_pilot_licence_gives_a_demonstration(self):
        _, bundle_sha = self.write_bundle('PKG-CARDIO-ECG-01', data={**SAMPLE_ECG_BUNDLE, 'bias': 9.9})
        future_expiry = (datetime.now(timezone.utc) + timedelta(days=14)).isoformat()
        signed = sign_license_bundle(
            self.private_key,
            package_code='PKG-CARDIO-ECG-01',
            license_type='pilot_trial',
            artifact_sha256=bundle_sha,
            model_ref='cardioai-ecg v2.0.0',
            expires_at=future_expiry,
        )
        guard = self.make_guard(signed)
        runtime = LocalModelRuntime(artifact_dir=self.artifact_dir)
        rules_score = LocalModelRuntime().run_inference(
            package_code='PKG-CARDIO-ECG-01', payload={'heart_rate_bpm': 72}
        )['risk_score']

        with mock.patch.object(runtime, 'score_with_trained_model', wraps=runtime.score_with_trained_model) as scorer:
            direct = runtime.run_inference(
                package_code='PKG-CARDIO-ECG-01',
                payload={'heart_rate_bpm': 72},
                license_status=guard.authorize_package('PKG-CARDIO-ECG-01'),
            )
            scorer.assert_not_called()
        self.assertEqual(direct['inference_engine'], 'clinical_rule_engine')
        self.assertEqual(direct['risk_score'], rules_score)
        self.assert_demonstration(direct)

        with self.serving(guard=guard, runtime=runtime) as (base, _):
            code, body = self.post_raw(
                f'{base}/v1/inference',
                json.dumps({'package_code': 'PKG-CARDIO-ECG-01', 'payload': {'heart_rate_bpm': 72}}).encode('utf-8'),
            )
            self.assertEqual(code, 201)
            self.assertEqual(body['inference_engine'], 'clinical_rule_engine')
            self.assertEqual(body['risk_score'], rules_score)
            self.assert_demonstration(body)
            fhir_code, saved_fhir = self.get_json(f"{base}{body['fhir_url']}")
            self.assertEqual(fhir_code, 200)
            self.assertTrue(saved_fhir['conclusion'].startswith('DEMONSTRATION ONLY: '))

    def test_changed_bundle_file_gives_a_demonstration(self):
        bundle_path, original_sha = self.write_bundle('PKG-CARDIO-ECG-01')
        signed = sign_license_bundle(
            self.private_key,
            package_code='PKG-CARDIO-ECG-01',
            license_type='buy_perpetual',
            artifact_sha256=original_sha,
            model_ref='cardioai-ecg v2.0.0',
        )
        guard = self.make_guard(signed)

        # Loaded once from the signed bytes: mutating the file afterwards does not alter the loaded bytes or hash.
        loaded_before_change = LocalModelRuntime(artifact_dir=self.artifact_dir)

        tampered = dict(SAMPLE_ECG_BUNDLE, bias=9.9)
        bundle_path.write_bytes(json.dumps(tampered, indent=2, sort_keys=True).encode('utf-8'))

        self.assertEqual(loaded_before_change.bundle_sha256('PKG-CARDIO-ECG-01'), original_sha)
        still_valid = loaded_before_change.run_inference(
            package_code='PKG-CARDIO-ECG-01',
            payload=SAMPLE_ECG_PAYLOAD,
            license_status=guard.authorize_package('PKG-CARDIO-ECG-01'),
        )
        self.assertFalse(still_valid['demonstration'])

        # A runtime that loads the changed bytes rejects them before scoring and answers with fixed threshold rules.
        loaded_after_change = LocalModelRuntime(artifact_dir=self.artifact_dir)
        self.assertNotEqual(loaded_after_change.bundle_sha256('PKG-CARDIO-ECG-01'), original_sha)
        low_risk_payload = {'heart_rate_bpm': 72}
        rules_score = LocalModelRuntime().run_inference(
            package_code='PKG-CARDIO-ECG-01', payload=low_risk_payload
        )['risk_score']
        with (
            mock.patch.object(
                loaded_after_change, 'score_with_trained_model', wraps=loaded_after_change.score_with_trained_model
            ) as scorer,
            self.serving(guard=guard, runtime=loaded_after_change) as (base, _),
        ):
            code, body = self.post_raw(
                f'{base}/v1/inference',
                json.dumps({'package_code': 'PKG-CARDIO-ECG-01', 'payload': low_risk_payload}).encode('utf-8'),
            )
            scorer.assert_not_called()
            self.assertEqual(code, 201)
            self.assertEqual(body['inference_engine'], 'clinical_rule_engine')
            self.assertEqual(body['risk_score'], rules_score)
            self.assert_demonstration(body)

    def test_no_licence_missing_hash_wrong_package_and_rules_only_give_demonstration(self):
        _, ecg_sha = self.write_bundle('PKG-CARDIO-ECG-01')
        _, cxr_sha = self.write_bundle('PKG-VISION-CXR-01')
        runtime = LocalModelRuntime(artifact_dir=self.artifact_dir)

        with mock.patch.object(runtime, 'score_with_trained_model', wraps=runtime.score_with_trained_model) as scorer:
            # 1. No licence passed to LocalModelRuntime
            no_lic = runtime.run_inference(package_code='PKG-CARDIO-ECG-01', payload=SAMPLE_ECG_PAYLOAD)
            self.assertEqual(no_lic['inference_engine'], 'clinical_rule_engine')
            self.assert_demonstration(no_lic)

            # 2. Paid licence with missing artifact_sha256
            missing_hash = sign_license_bundle(
                self.private_key,
                package_code='PKG-CARDIO-ECG-01',
                license_type='buy_perpetual',
                artifact_sha256='',
            )
            guard_missing = self.make_guard(missing_hash)
            res_missing = runtime.run_inference(
                package_code='PKG-CARDIO-ECG-01',
                payload=SAMPLE_ECG_PAYLOAD,
                license_status=guard_missing.authorize_package('PKG-CARDIO-ECG-01'),
            )
            self.assertEqual(res_missing['inference_engine'], 'clinical_rule_engine')
            self.assert_demonstration(res_missing)

            # 3. Paid licence for a different package code
            wrong_pkg = sign_license_bundle(
                self.private_key,
                package_code='PKG-METABOLIC-CGM-01',
                license_type='buy_perpetual',
                artifact_sha256=ecg_sha,
            )
            guard_wrong = self.make_guard(wrong_pkg)
            res_wrong = runtime.run_inference(
                package_code='PKG-CARDIO-ECG-01',
                payload=SAMPLE_ECG_PAYLOAD,
                license_status=guard_wrong.authorize_package('PKG-METABOLIC-CGM-01'),
            )
            self.assertEqual(res_wrong['inference_engine'], 'clinical_rule_engine')
            self.assert_demonstration(res_wrong)

            # 4. Paid licence for a rules-only modality (no trained weights produced the score)
            cxr_lic = sign_license_bundle(
                self.private_key,
                package_code='PKG-VISION-CXR-01',
                license_type='buy_perpetual',
                artifact_sha256=cxr_sha,
            )
            guard_cxr = self.make_guard(cxr_lic)
            res_cxr = runtime.run_inference(
                package_code='PKG-VISION-CXR-01',
                payload={'cardiothoracic_ratio': 0.56},
                license_status=guard_cxr.authorize_package('PKG-VISION-CXR-01'),
            )
            self.assert_demonstration(res_cxr)
            scorer.assert_not_called()

    def test_verify_package_artifact_refuses_files_the_runtime_does_not_run(self):
        pkg_dir = self.artifact_dir / 'PKG-CARDIO-ECG-01'
        pkg_dir.mkdir(parents=True, exist_ok=True)
        onnx_bytes = b'fake-onnx-binary-not-executed-by-runtime'
        onnx_sha = hashlib.sha256(onnx_bytes).hexdigest()
        (pkg_dir / 'model.onnx').write_bytes(onnx_bytes)
        (self.artifact_dir / 'PKG-CARDIO-ECG-01.onnx').write_bytes(onnx_bytes)

        guard = EdgeLicenseGuard(
            public_key=self.public_key_hex,
            hardware_fingerprint=HW_FP,
            artifact_dir=self.artifact_dir,
        )

        # Only ONNX files exist: must fail because the runtime only runs model_bundle.json.
        ok_only_onnx, msg_only_onnx = guard.verify_package_artifact('PKG-CARDIO-ECG-01', onnx_sha)
        self.assertFalse(ok_only_onnx)
        self.assertIn('model_bundle.json', msg_only_onnx)

        # Both model.onnx and model_bundle.json exist: ONNX hash must fail, bundle hash must pass.
        bundle_path, bundle_sha = self.write_bundle('PKG-CARDIO-ECG-01')
        ok_onnx_hash, _ = guard.verify_package_artifact('PKG-CARDIO-ECG-01', onnx_sha)
        self.assertFalse(ok_onnx_hash)
        ok_bundle_hash, msg_bundle = guard.verify_package_artifact('PKG-CARDIO-ECG-01', bundle_sha)
        self.assertTrue(ok_bundle_hash, msg_bundle)

        # Mutating model_bundle.json invalidates it, and empty hashes / path traversal fail closed.
        bundle_path.write_bytes(b'{}')
        self.assertFalse(guard.verify_package_artifact('PKG-CARDIO-ECG-01', bundle_sha)[0])
        self.assertFalse(guard.verify_package_artifact('PKG-CARDIO-ECG-01', '')[0])
        self.assertFalse(guard.verify_package_artifact('../PKG-CARDIO-ECG-01', bundle_sha)[0])

    def test_non_object_json_returns_400(self):
        signed = sign_license_bundle(self.private_key, package_code='PKG-CARDIO-ECG-01')
        guard = self.make_guard(signed)
        runtime = LocalModelRuntime()

        with self.serving(guard=guard, runtime=runtime) as (base, _):
            for raw in (b'[1, 2, 3]', b'"hello"', b'42', b'true', b'null'):
                with self.subTest(raw=raw):
                    code, body = self.post_raw(f'{base}/v1/inference', raw)
                    self.assertEqual(code, 400)
                    self.assertIn('JSON object', body['detail'])

            sync_code, sync_body = self.post_raw(f'{base}/v1/sync', b'[]')
            self.assertEqual(sync_code, 400)
            self.assertIn('JSON object', sync_body['detail'])

            bad_payload_code, bad_payload_body = self.post_raw(
                f'{base}/v1/inference',
                json.dumps({'package_code': 'PKG-CARDIO-ECG-01', 'payload': []}).encode('utf-8'),
            )
            self.assertEqual(bad_payload_code, 400)
            self.assertIn('payload must be a JSON object', bad_payload_body['detail'])

    def test_local_token_strips_whitespace_and_compares_bytes(self):
        signed = sign_license_bundle(self.private_key, package_code='PKG-CARDIO-ECG-01')
        guard = self.make_guard(signed)
        runtime = LocalModelRuntime()

        with self.serving(guard=guard, runtime=runtime, local_token='  lan-secret-token \n') as (base, _):
            code_hdr, _ = self.get_json(f'{base}/v1/models', headers={'X-Edge-Token': '  lan-secret-token '})
            self.assertEqual(code_hdr, 200)

            code_bearer, _ = self.get_json(
                f'{base}/v1/models', headers={'Authorization': 'Bearer   lan-secret-token '}
            )
            self.assertEqual(code_bearer, 200)

            code_wrong, _ = self.get_json(f'{base}/v1/models', headers={'X-Edge-Token': 'wrong-token'})
            self.assertEqual(code_wrong, 401)

            # Non-ASCII header value must return 401 cleanly instead of raising TypeError.
            code_non_ascii, _ = self.get_json(f'{base}/v1/models', headers={'X-Edge-Token': 'caf\xe9'})
            self.assertEqual(code_non_ascii, 401)

        with self.serving(guard=guard, runtime=runtime, local_token='   ') as (base, _):
            code_blank, _ = self.get_json(f'{base}/v1/models')
            self.assertEqual(code_blank, 200)

    def test_unknown_package_or_modality_is_refused(self):
        runtime = LocalModelRuntime()

        # Known packages and explicit known modalities keep working.
        for pkg_code, expected_modality, payload in (
            ('PKG-CARDIO-ECG-01', 'ecg_biosignal', {'heart_rate_bpm': 72}),
            ('PKG-METABOLIC-CGM-01', 'glycemic_metabolic', {'hba1c_pct': 5.4}),
            ('PKG-VISION-CXR-01', 'chest_xray_dicom', {'cardiothoracic_ratio': 0.45}),
            ('PKG-LAB-RISK-01', 'clinical_lab_panel', {'spo2_pct': 98}),
        ):
            with self.subTest(package_code=pkg_code):
                res = runtime.run_inference(package_code=pkg_code, payload=payload)
                self.assertEqual(res['modality'], expected_modality)

        custom = runtime.run_inference(
            package_code='PKG-CUSTOM-ECG-02',
            payload={'modality': 'ecg_biosignal', 'heart_rate_bpm': 78},
        )
        self.assertEqual(custom['modality'], 'ecg_biosignal')

        # Unknown package without modality, unknown modality, or non-string modality are refused.
        for pkg_code, payload in (
            ('PKG-UNKNOWN-99', {}),
            ('PKG-UNKNOWN-99', {'modality': 'pathology_wsi'}),
            ('PKG-UNKNOWN-99', {'modality': 'CR'}),
            ('PKG-UNKNOWN-99', {'modality': 123}),
        ):
            with self.subTest(refused=(pkg_code, payload)):
                with self.assertRaises(UnsupportedModalityError):
                    runtime.run_inference(package_code=pkg_code, payload=payload)

        # HTTP server refuses unknown package/modality with 400 and records no telemetry row.
        guard = self.make_guard(
            sign_license_bundle(self.private_key, package_code='PKG-UNKNOWN-99'),
        )
        with self.serving(guard=guard, runtime=runtime) as (base, telemetry):
            for pkg_code, payload in (
                ('PKG-UNKNOWN-99', {}),
                ('PKG-UNKNOWN-99', {'modality': 'pathology_wsi'}),
                ('PKG-UNKNOWN-99', {'modality': 'CR'}),
            ):
                with self.subTest(http_refused=(pkg_code, payload)):
                    code, body = self.post_raw(
                        f'{base}/v1/inference',
                        json.dumps({'package_code': pkg_code, 'payload': payload}).encode('utf-8'),
                    )
                    self.assertEqual(code, 400)
                    self.assertIn('detail', body)
            self.assertEqual(telemetry.total_count(), 0)

    def test_known_package_decides_modality_and_multimodal_risk_is_supported(self):
        runtime = LocalModelRuntime()

        # Known package decides even when the payload carries a DICOM modality such as "CR" or another value.
        cxr = runtime.run_inference(
            package_code='PKG-VISION-CXR-01',
            payload={'modality': 'CR', 'cardiothoracic_ratio': 0.58},
        )
        self.assertEqual(cxr['modality'], 'chest_xray_dicom')
        self.assertEqual(cxr['inference_engine'], 'edge_imaging_triage')

        ecg = runtime.run_inference(
            package_code='PKG-CARDIO-ECG-01',
            payload={'modality': 'clinical_lab_panel', 'heart_rate_bpm': 72},
        )
        self.assertEqual(ecg['modality'], 'ecg_biosignal')

        # multimodal_risk routes to the multi-factor lab engine, matching the hosted service.
        multimodal = runtime.run_inference(
            package_code='PKG-CUSTOM-MM-01',
            payload={'modality': 'multimodal_risk', 'spo2_pct': 89, 'egfr_ml_min': 45},
        )
        self.assertEqual(multimodal['modality'], 'multimodal_risk')
        self.assertEqual(multimodal['inference_engine'], 'edge_multifactor_lab')
        self.assertIn(multimodal['risk_tier'], {'high', 'critical'})
        self.assertEqual(multimodal['fhir_diagnostic_report']['category'][0]['coding'][0]['code'], 'LAB')
        self.assert_demonstration(multimodal)

        guard = self.make_guard(
            sign_license_bundle(self.private_key, package_code='PKG-VISION-CXR-01'),
            sign_license_bundle(self.private_key, package_code='PKG-CUSTOM-MM-01'),
        )
        with self.serving(guard=guard, runtime=runtime) as (base, _):
            cxr_code, cxr_body = self.post_raw(
                f'{base}/v1/inference',
                json.dumps({
                    'package_code': 'PKG-VISION-CXR-01',
                    'payload': {'modality': 'CR', 'cardiothoracic_ratio': 0.56},
                }).encode('utf-8'),
            )
            self.assertEqual(cxr_code, 201)
            self.assertEqual(cxr_body['modality'], 'chest_xray_dicom')

            mm_code, mm_body = self.post_raw(
                f'{base}/v1/inference',
                json.dumps({
                    'package_code': 'PKG-CUSTOM-MM-01',
                    'payload': {'modality': 'multimodal_risk', 'egfr_ml_min': 48},
                }).encode('utf-8'),
            )
            self.assertEqual(mm_code, 201)
            self.assertEqual(mm_body['modality'], 'multimodal_risk')
            self.assertEqual(mm_body['inference_engine'], 'edge_multifactor_lab')

    def test_telemetry_has_partial_index_for_unsynced_rows(self):
        OfflineTelemetryQueue(self.db_path)
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_local_runs_unsynced'"
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertIn('WHERE synced = 0', row[0])
            plan = conn.execute(
                'EXPLAIN QUERY PLAN SELECT COUNT(*) FROM local_runs WHERE synced = 0'
            ).fetchall()
        plan_text = ' '.join(str(col) for entry in plan for col in entry)
        self.assertIn('idx_local_runs_unsynced', plan_text)
