"""
Zero-Django Offline Clinical Inference & HL7 FHIR R4 Engine for Hospital Edge Appliances & OEM Hardware.

Supports:
  1. Loading trained, SHA-256-verified Multition model bundles (exported by `ml_pipelines/`) for
     calibrated logistic/linear probability scoring.
  2. Multi-modality clinical feature extraction & transparent risk factor attribution for
     ECG (CardioAI), Blood Sugar / CGM (MetabolicAI), Chest X-Ray / Scans (VisionAI), and Lab Panels.
  3. HL7 FHIR R4 DiagnosticReport generation completely inside the hospital LAN (zero outbound PHI).

When no validated trained bundle answers, the report is labelled as a demonstration.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from multition_edge.license_guard import LicenseStatus
from multition_edge.readings import (
    ANALYSIS_PAUSED_MESSAGE,
    OTHER_FORMS,
    READINGS,
    AnalysisPaused,
    note_extensions,
    nothing_reached_factor,
    read_readings,
    scan_label,
)


def analysis_is_on() -> bool:
    """CLINICAL_ANALYSIS_ENABLED of this device. No clinician has confirmed the rules, so it is off unless set."""
    return os.environ.get('CLINICAL_ANALYSIS_ENABLED', '').strip().lower() in {'1', 'true', 'yes', 'on'}


CLINICAL_SAFETY_NOTICE = (
    'Assistive analysis output generated offline by a governed Multition Health Tech Edge Appliance. '
    'Must be reviewed and interpreted alongside patient history by a licensed clinician. '
    'Not for autonomous clinical diagnosis or unverified treatment decisions.'
)

# Used instead whenever fixed threshold rules, not a trained bundle, produced the answer.
DEMONSTRATION_NOTICE = (
    'Demonstration output from fixed threshold rules. No trained or validated model produced it. '
    'It must not be used for diagnosis, triage or treatment.'
)
DEMONSTRATION_REF = 'Fixed threshold rules (demonstration, no trained model)'
TRAINED_ENGINE = 'trained_ml_artifact'
PAID_LICENSE_TYPES = frozenset({'rent_subscription', 'buy_perpetual', 'oem_embedded'})

PACKAGE_MODALITY_MAP = {
    'PKG-CARDIO-ECG-01': 'ecg_biosignal',
    'PKG-METABOLIC-CGM-01': 'glycemic_metabolic',
    'PKG-VISION-CXR-01': 'chest_xray_dicom',
    'PKG-LAB-RISK-01': 'clinical_lab_panel',
}
SUPPORTED_MODALITIES = frozenset(PACKAGE_MODALITY_MAP.values()) | {'multimodal_risk'}


class UnsupportedModalityError(ValueError):
    """Raised when a request names an unknown package code or unsupported modality."""


def _clamp(val: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, val))


def _tier(score: float) -> str:
    if score >= 0.80:
        return 'critical'
    if score >= 0.62:
        return 'high'
    if score >= 0.42:
        return 'elevated'
    if score >= 0.22:
        return 'moderate'
    return 'low'


# The reading behind each model input whose name is not the name of a reading.
MODEL_INPUT_READINGS = {
    'rr_cv_pct': 'rr_intervals_ms',
    'abs_st_deviation_mm': 'st_deviation_mm',
    'time_in_range_pct': 'glucose_readings_24h',
    'glycemic_cv_pct': 'glucose_readings_24h',
}


class LocalModelRuntime:
    """Loads optional trained `model_bundle.json` weights from disk; uses them only with a verified paid license."""

    def __init__(self, artifact_dir: str | Path | None = None):
        self.artifact_dir = Path(artifact_dir) if artifact_dir else None
        self._bundles: dict[str, dict[str, Any]] = {}
        self._bundle_hashes: dict[str, str] = {}
        if self.artifact_dir and self.artifact_dir.is_dir():
            for bundle_path in sorted(self.artifact_dir.rglob('model_bundle.json')):
                if not bundle_path.is_file():
                    continue
                try:
                    raw_bytes = bundle_path.read_bytes()
                    digest = hashlib.sha256(raw_bytes).hexdigest()
                    data = json.loads(raw_bytes.decode('utf-8'))
                    if not isinstance(data, dict):
                        continue
                    pkg_code = data.get('package_code')
                    if isinstance(pkg_code, str) and pkg_code.strip():
                        code = pkg_code.strip()
                        canonical_path = self.artifact_dir / code / 'model_bundle.json'
                        if code not in self._bundles or bundle_path == canonical_path:
                            self._bundles[code] = data
                            self._bundle_hashes[code] = digest
                except (OSError, ValueError):
                    continue

    def bundle_sha256(self, package_code: str) -> str:
        """Return the SHA-256 hex digest of the loaded model_bundle.json bytes, or ''."""
        return self._bundle_hashes.get(package_code, '')

    def _bundle_is_validated(self, package_code: str, license_status: LicenseStatus | None) -> bool:
        if not isinstance(license_status, LicenseStatus) or license_status.valid is not True:
            return False
        if license_status.package_code != package_code:
            return False
        if (license_status.license_type or '').strip().lower() not in PAID_LICENSE_TYPES:
            return False
        if package_code not in self._bundles:
            return False
        loaded_sha = self._bundle_hashes.get(package_code, '').strip().lower()
        licensed_sha = (license_status.artifact_sha256 or '').strip().lower()
        if not loaded_sha or not licensed_sha:
            return False
        return hmac.compare_digest(loaded_sha.encode('utf-8'), licensed_sha.encode('utf-8'))

    def _parse_requested_modality(self, raw_modality: Any) -> str:
        if raw_modality is None:
            return ''
        if not isinstance(raw_modality, str):
            raise UnsupportedModalityError('Field "modality" must be a string.')
        return raw_modality.strip()

    def _resolve_modality(
        self,
        package_code: str,
        payload: dict[str, Any],
        *,
        modality: Any = None,
    ) -> str:
        named = self._parse_requested_modality(modality)
        mapped_modality = PACKAGE_MODALITY_MAP.get(package_code)
        if mapped_modality is not None:
            # The payload may have a "modality" of its own, such as CR or DX in an X-ray. It means something else.
            if named and named != mapped_modality:
                raise UnsupportedModalityError(
                    f'Modality "{named}" does not match package "{package_code}" (expected "{mapped_modality}").'
                )
            return mapped_modality

        in_payload = self._parse_requested_modality(payload.get('modality'))
        if named and in_payload and named != in_payload:
            raise UnsupportedModalityError('Conflicting modality values supplied in request and payload.')
        requested_modality = named or in_payload
        if not requested_modality:
            raise UnsupportedModalityError(
                f'Unknown package code "{package_code}". Supply a supported modality: '
                f'{", ".join(sorted(SUPPORTED_MODALITIES))}.'
            )
        if requested_modality not in SUPPORTED_MODALITIES:
            raise UnsupportedModalityError(
                f'Unsupported modality "{requested_modality}". Supported modalities: '
                f'{", ".join(sorted(SUPPORTED_MODALITIES))}.'
            )
        return requested_modality

    def score_with_trained_model(self, package_code: str, feature_map: dict[str, float]) -> float | None:
        bundle = self._bundles.get(package_code)
        if not bundle:
            return None
        feature_names = bundle.get('feature_names') or []
        means = bundle.get('feature_means') or []
        stds = bundle.get('feature_stds') or []
        weights = bundle.get('weights') or []
        bias = float(bundle.get('bias', 0.0))
        temperature = max(0.05, float(bundle.get('calibration_temperature', 1.0)))
        if not (len(feature_names) == len(means) == len(stds) == len(weights) and feature_names):
            return None

        logit = bias
        for name, mean, std, w in zip(feature_names, means, stds, weights):
            raw_x = float(feature_map.get(name, mean))
            norm_x = (raw_x - float(mean)) / (float(std) if float(std) > 1e-8 else 1.0)
            logit += norm_x * float(w)

        scaled = max(-30.0, min(30.0, logit / temperature))
        return round(1.0 / (1.0 + math.exp(-scaled)), 4)

    def _not_in_trained_model(self, package_code: str, modality: str) -> tuple[str, ...]:
        """The readings of a modality that the loaded model has no input for."""
        inputs = self._bundles[package_code]['feature_names']
        scored = {MODEL_INPUT_READINGS.get(name, name) for name in inputs}
        return tuple(name for name in READINGS[modality] if OTHER_FORMS.get(name, name) not in scored)

    def run_inference(
        self,
        *,
        package_code: str,
        payload: dict[str, Any],
        modality: str | None = None,
        model_ref: str = '',
        reference_code: str = '',
        external_study_ref: str = '',
        license_status: LicenseStatus | None = None,
    ) -> dict[str, Any]:
        if not analysis_is_on():
            raise AnalysisPaused(ANALYSIS_PAUSED_MESSAGE)
        if not isinstance(package_code, str) or not package_code.strip():
            raise UnsupportedModalityError('package_code is required.')
        if not isinstance(payload, dict):
            raise UnsupportedModalityError('payload must be a JSON object.')
        pkg_code = package_code.strip()
        resolved_modality = self._resolve_modality(pkg_code, payload, modality=modality)
        use_trained = self._bundle_is_validated(pkg_code, license_status)
        effective_ref = (
            model_ref
            or (license_status.model_ref if isinstance(license_status, LicenseStatus) else '')
            or f'{pkg_code} (Edge Offline)'
        )

        if resolved_modality == 'ecg_biosignal':
            res = self._analyze_ecg(pkg_code, payload, effective_ref, use_trained=use_trained)
        elif resolved_modality == 'glycemic_metabolic':
            res = self._analyze_glycemic(pkg_code, payload, effective_ref, use_trained=use_trained)
        elif resolved_modality == 'chest_xray_dicom':
            res = self._analyze_imaging(payload, effective_ref)
        elif resolved_modality in {'clinical_lab_panel', 'multimodal_risk'}:
            res = self._analyze_lab(payload, effective_ref)
        else:
            raise UnsupportedModalityError(f'Unsupported modality "{resolved_modality}".')

        validated = use_trained and res['inference_engine'] == TRAINED_ENGINE
        res['demonstration'] = not validated
        if res['demonstration']:
            effective_ref = DEMONSTRATION_REF
            report = res['clinical_report']
            report['summary'] = f"DEMONSTRATION ONLY: {report['summary']}"
            report['model_reference'] = DEMONSTRATION_REF
            report['safety_disclaimer'] = DEMONSTRATION_NOTICE

        fhir = build_edge_fhir_report(
            reference_code=reference_code or f'EDGE-{pkg_code}',
            external_study_ref=external_study_ref,
            package_code=pkg_code,
            model_ref=effective_ref,
            modality=resolved_modality,
            risk_score=res['risk_score'],
            risk_tier=res['risk_tier'],
            confidence_score=res['confidence_score'],
            clinical_report=res['clinical_report'],
        )
        res['modality'] = resolved_modality
        res['fhir_diagnostic_report'] = fhir
        return res

    def _analyze_ecg(
        self, package_code: str, payload: dict[str, Any], model_ref: str, *, use_trained: bool = False
    ) -> dict[str, Any]:
        readings = read_readings('ecg_biosignal', payload)
        hr = readings['heart_rate_bpm']
        pr = readings['pr_interval_ms']
        qrs = readings['qrs_duration_ms']
        qtc = readings['qtc_ms']
        st_dev = readings['st_deviation_mm']
        has_intervals = readings.given('rr_intervals_ms')
        rr_list = readings['rr_intervals_ms']
        rr_cv = round((statistics.pstdev(rr_list) / statistics.mean(rr_list)) * 100.0, 2) if has_intervals else 0.0
        irregular = readings['irregular_rhythm'] or rr_cv >= 12.0
        rhythm_given = has_intervals or readings.given('irregular_rhythm')

        factors = []
        rule_score = 0.08
        if hr > 110:
            rule_score += min(0.30, 0.14 + (hr - 110) * 0.004)
            factors.append({'factor': 'Tachycardia', 'measured': f'{hr:.0f} BPM', 'impact': 0.22, 'direction': 'risk_up'})
        elif hr < 50:
            rule_score += 0.22
            factors.append({'factor': 'Bradycardia', 'measured': f'{hr:.0f} BPM', 'impact': 0.22, 'direction': 'risk_up'})
        if irregular:
            rule_score += 0.30
            factors.append({'factor': 'R-R Irregularity (AFib-Style Pattern)', 'measured': f'CV {rr_cv:.1f}%' if has_intervals else 'Flagged irregular', 'impact': 0.30, 'direction': 'risk_up'})
        if qtc >= 470:
            rule_score += 0.26
            factors.append({'factor': 'QTc Prolongation', 'measured': f'{qtc:.0f} ms', 'impact': 0.26, 'direction': 'risk_up'})
        if abs(st_dev) >= 1.0:
            rule_score += 0.35
            factors.append({'factor': 'ST-Segment Deviation', 'measured': f'{st_dev:+.1f} mm', 'impact': 0.35, 'direction': 'risk_up'})
        if qrs >= 120:
            rule_score += 0.16
            factors.append({'factor': 'QRS Widening', 'measured': f'{qrs:.0f} ms', 'impact': 0.16, 'direction': 'risk_up'})

        ml_prob = (
            self.score_with_trained_model(
                package_code,
                {
                    'heart_rate_bpm': hr,
                    'rr_cv_pct': rr_cv,
                    'pr_interval_ms': pr,
                    'qrs_duration_ms': qrs,
                    'qtc_ms': qtc,
                    'abs_st_deviation_mm': abs(st_dev),
                },
            )
            if use_trained
            else None
        )
        risk_score = ml_prob if ml_prob is not None else round(_clamp(rule_score, 0.04, 0.98), 4)
        risk_score = readings.lowest_score(risk_score)  # with trained weights too: they were never checked this far out
        factors = [*readings.limit_factors(), *factors]
        not_scored = (
            self._not_in_trained_model(package_code, 'ecg_biosignal') if ml_prob is not None else ('pr_interval_ms',)
        )
        tier = _tier(risk_score)
        return {
            'risk_score': risk_score,
            'risk_tier': tier,
            'confidence_score': 0.89 if ml_prob is not None else 0.85,
            'inference_engine': TRAINED_ENGINE if ml_prob is not None else 'clinical_rule_engine',
            'clinical_report': readings.add_notes({
                'summary': f'Edge CardioAI ECG Analysis: Risk Tier {tier.upper()} (Score {risk_score:.2f}).',
                'model_reference': model_ref,
                'metrics': {
                    'heart_rate_bpm': hr,
                    'pr_interval_ms': readings.metric('pr_interval_ms', pr),
                    'qrs_duration_ms': readings.metric('qrs_duration_ms', qrs),
                    'qtc_ms': readings.metric('qtc_ms', qtc),
                    'st_deviation_mm': readings.metric('st_deviation_mm', st_dev),
                    'rr_variability_cv_pct': readings.metric('rr_intervals_ms', rr_cv),
                },
                'risk_factors': factors or [nothing_reached_factor(f'{hr:.0f} BPM' if rhythm_given else f'{hr:.0f} BPM, rhythm not given')],
                'safety_disclaimer': CLINICAL_SAFETY_NOTICE,
            }, not_scored=not_scored),
        }

    def _analyze_glycemic(
        self, package_code: str, payload: dict[str, Any], model_ref: str, *, use_trained: bool = False
    ) -> dict[str, Any]:
        readings = read_readings('glycemic_metabolic', payload)
        fasting = readings['fasting_glucose_mmol']
        hba1c = readings['hba1c_pct']
        resting_hr = readings['resting_hr_bpm']
        sbp = readings['systolic_bp_mmhg']
        bmi = readings['bmi']
        series = readings['glucose_readings_24h'] or []
        if series:
            mean_g = statistics.mean(series)
            cv_pct = (statistics.pstdev(series) / mean_g * 100.0) if len(series) > 1 and mean_g > 0 else 0.0
            tir = round(sum(1 for v in series if 3.9 <= v <= 10.0) / len(series) * 100.0, 1)
            tbr = round(sum(1 for v in series if v < 3.9) / len(series) * 100.0, 1)
            min_g = min(series)
        else:
            # Placeholders for the scoring rules only. The report never shows them, because nobody measured them.
            mean_g, cv_pct, tir, tbr, min_g = fasting, 18.0, 78.0, 1.0, fasting - 0.5

        factors = []
        rule_score = 0.08
        if hba1c >= 6.5:
            rule_score += 0.25 if hba1c < 8.0 else 0.36
            factors.append({'factor': 'Elevated HbA1c', 'measured': f'{hba1c:.1f}%', 'impact': 0.28, 'direction': 'risk_up'})
        if tbr >= 4.0 or min_g < 3.9:
            rule_score += 0.30
            factors.append({'factor': 'Hypoglycemia Exposure', 'measured': f'TBR {tbr:.1f}% (min {min_g:.1f} mmol/L)' if series else f'Fasting {fasting:.1f} mmol/L', 'impact': 0.30, 'direction': 'risk_up'})
        if cv_pct >= 36.0:
            rule_score += 0.18
            factors.append({'factor': 'High Glycemic Variability', 'measured': f'CV {cv_pct:.1f}%', 'impact': 0.18, 'direction': 'risk_up'})
        if resting_hr >= 88 or sbp >= 140:
            rule_score += 0.15
            factors.append({'factor': 'Cardiometabolic Load', 'measured': readings.measured(('resting_hr_bpm', f'HR {resting_hr:.0f}'), ('systolic_bp_mmhg', f'SBP {sbp:.0f}')), 'impact': 0.15, 'direction': 'risk_up'})

        ml_prob = (
            self.score_with_trained_model(
                package_code,
                {
                    'fasting_glucose_mmol': fasting,
                    'hba1c_pct': hba1c,
                    'time_in_range_pct': tir,
                    'glycemic_cv_pct': cv_pct,
                    'systolic_bp_mmhg': sbp,
                    'bmi': bmi,
                },
            )
            if use_trained
            else None
        )
        risk_score = ml_prob if ml_prob is not None else round(_clamp(rule_score, 0.05, 0.98), 4)
        risk_score = readings.lowest_score(risk_score)
        factors = [*readings.limit_factors(), *factors]
        if ml_prob is not None:
            not_scored = self._not_in_trained_model(package_code, 'glycemic_metabolic')
        else:
            not_scored = ('bmi', 'fasting_glucose_mmol') if series else ('bmi',)
        tier = _tier(risk_score)
        return {
            'risk_score': risk_score,
            'risk_tier': tier,
            'confidence_score': 0.88 if ml_prob is not None else 0.84,
            'inference_engine': TRAINED_ENGINE if ml_prob is not None else 'clinical_rule_engine',
            'clinical_report': readings.add_notes({
                'summary': (
                    f'Edge MetabolicAI Assessment: TIR {tir:.1f}%, Mean {mean_g:.1f} mmol/L, Risk {tier.upper()}.'
                    if series
                    else f'Edge MetabolicAI Assessment: no glucose series given, Risk {tier.upper()}.'
                ),
                'model_reference': model_ref,
                'metrics': {
                    'time_in_range_pct': tir if series else None,
                    'time_below_range_pct': tbr if series else None,
                    'mean_glucose_mmol_l': round(mean_g, 2) if series else None,
                    'glycemic_variability_cv_pct': round(cv_pct, 1) if series else None,
                    'hba1c_pct': readings.metric('hba1c_pct', hba1c),
                },
                'risk_factors': factors or [nothing_reached_factor(f'TIR {tir:.1f}%' if series else readings.measured(('fasting_glucose_mmol', f'Fasting {fasting:.1f} mmol/L'), ('hba1c_pct', f'HbA1c {hba1c:.1f}%')))],
                'safety_disclaimer': CLINICAL_SAFETY_NOTICE,
            }, not_scored=not_scored),
        }

    def _analyze_imaging(self, payload: dict[str, Any], model_ref: str) -> dict[str, Any]:
        readings = read_readings('chest_xray_dicom', payload)
        given_scan_type, scan_type = scan_label(payload)
        ctr = readings['cardiothoracic_ratio']
        opacity = readings['pulmonary_opacity_score']
        effusion = readings['pleural_effusion_score']
        pneumo = readings['pneumothorax_score']
        snr = readings['image_quality_snr_db']

        factors = []
        score = 0.07
        if snr < 16.0:
            factors.append({'factor': 'Image Quality Gate Warning', 'measured': f'SNR {snr:.1f} dB', 'impact': 0.12, 'direction': 'quality_warn'})
        if pneumo >= 0.45:
            score += 0.55
            factors.append({'factor': 'Pneumothorax Triage Signal', 'measured': f'p={pneumo:.2f}', 'impact': 0.55, 'direction': 'risk_up'})
        if opacity >= 0.40:
            score += 0.30
            factors.append({'factor': 'Pulmonary Opacity', 'measured': f'p={opacity:.2f}', 'impact': 0.30, 'direction': 'risk_up'})
        if ctr > 0.50:
            score += 0.22
            factors.append({'factor': 'Cardiomegaly Indicator', 'measured': f'CTR {ctr:.2f}', 'impact': 0.22, 'direction': 'risk_up'})
        if effusion >= 0.35:
            score += 0.20
            factors.append({'factor': 'Pleural Effusion Signal', 'measured': f'p={effusion:.2f}', 'impact': 0.20, 'direction': 'risk_up'})

        factors = [*readings.limit_factors(), *factors]
        risk_score = round(_clamp(readings.lowest_score(score), 0.04, 0.99), 4)
        tier = _tier(risk_score)
        return {
            'risk_score': risk_score,
            'risk_tier': tier,
            'confidence_score': 0.87 if snr >= 16.0 else 0.62,
            'inference_engine': 'edge_imaging_triage',
            'clinical_report': readings.add_notes({
                'summary': f'Edge VisionAI {scan_type}: Priority {tier.upper()} (Score {risk_score:.2f}).',
                'model_reference': model_ref,
                'metrics': {
                    'scan_type': given_scan_type,
                    'cardiothoracic_ratio': readings.metric('cardiothoracic_ratio', ctr),
                    'pulmonary_opacity_score': readings.metric('pulmonary_opacity_score', opacity),
                    'pleural_effusion_score': readings.metric('pleural_effusion_score', effusion),
                    'pneumothorax_score': readings.metric('pneumothorax_score', pneumo),
                    'image_quality_snr_db': readings.metric('image_quality_snr_db', snr),
                },
                'risk_factors': factors or [nothing_reached_factor(readings.measured(('cardiothoracic_ratio', f'CTR {ctr:.2f}')))],
                'safety_disclaimer': CLINICAL_SAFETY_NOTICE,
            }, not_scored=('suspicious_nodule_mm',)),
        }

    def _analyze_lab(self, payload: dict[str, Any], model_ref: str) -> dict[str, Any]:
        readings = read_readings('clinical_lab_panel', payload)
        egfr = readings['egfr_ml_min']
        crp = readings['crp_mg_l']
        spo2 = readings['spo2_pct']
        sbp = readings['systolic_bp_mmhg']
        factors = []
        score = 0.06
        if spo2 < 93.0:
            score += 0.35
            factors.append({'factor': 'Hypoxemia', 'measured': f'{spo2:.0f}%', 'impact': 0.35, 'direction': 'risk_up'})
        if egfr < 60.0:
            score += 0.26
            factors.append({'factor': 'Reduced eGFR', 'measured': f'{egfr:.0f} mL/min', 'impact': 0.26, 'direction': 'risk_up'})
        if crp >= 10.0:
            score += 0.20
            factors.append({'factor': 'Elevated CRP', 'measured': f'{crp:.1f} mg/L', 'impact': 0.20, 'direction': 'risk_up'})
        if sbp >= 145.0:
            score += 0.16
            factors.append({'factor': 'Hypertensive SBP', 'measured': f'{sbp:.0f} mmHg', 'impact': 0.16, 'direction': 'risk_up'})
        factors = [*readings.limit_factors(), *factors]
        risk_score = round(_clamp(readings.lowest_score(score), 0.04, 0.98), 4)
        tier = _tier(risk_score)
        return {
            'risk_score': risk_score,
            'risk_tier': tier,
            'confidence_score': 0.86,
            'inference_engine': 'edge_multifactor_lab',
            'clinical_report': readings.add_notes({
                'summary': f'Edge Multi-Factor Lab Panel: {tier.upper()} Risk (Score {risk_score:.2f}).',
                'model_reference': model_ref,
                'metrics': {
                    'egfr_ml_min': readings.metric('egfr_ml_min', egfr),
                    'crp_mg_l': readings.metric('crp_mg_l', crp),
                    'spo2_pct': readings.metric('spo2_pct', spo2),
                    'systolic_bp_mmhg': readings.metric('systolic_bp_mmhg', sbp),
                },
                'risk_factors': factors or [nothing_reached_factor(readings.measured(('spo2_pct', f'SpO2 {spo2:.0f}%'), ('systolic_bp_mmhg', f'SBP {sbp:.0f}')))],
                'safety_disclaimer': CLINICAL_SAFETY_NOTICE,
            }, not_scored=('ldl_mmol_l', 'hba1c_pct')),
        }


def build_edge_fhir_report(
    *,
    reference_code: str,
    external_study_ref: str,
    package_code: str,
    model_ref: str,
    modality: str,
    risk_score: float,
    risk_tier: str,
    confidence_score: float,
    clinical_report: dict[str, Any],
) -> dict[str, Any]:
    """Generate an HL7 FHIR R4 DiagnosticReport locally inside the hospital LAN."""
    observations = [
        {
            'resourceType': 'Observation',
            'id': 'obs-risk-score',
            'status': 'preliminary',
            'code': {'text': f'{package_code} Composite Risk Score'},
            'valueQuantity': {'value': risk_score, 'unit': 'probability'},
            'interpretation': [{'text': risk_tier.upper()}],
        },
        {
            'resourceType': 'Observation',
            'id': 'obs-confidence',
            'status': 'preliminary',
            'code': {
                'text': 'Demonstration confidence (set by rules, not calibrated)'
                if model_ref == DEMONSTRATION_REF
                else 'Model Confidence'
            },
            'valueQuantity': {'value': confidence_score, 'unit': 'probability'},
        },
    ]
    return {
        'resourceType': 'DiagnosticReport',
        'id': reference_code,
        'status': 'preliminary',
        'category': [{'coding': [{'system': 'http://terminology.hl7.org/CodeSystem/v2-0074', 'code': 'RAD' if modality == 'chest_xray_dicom' else 'LAB'}]}],
        'code': {'text': f'{package_code} ({model_ref}) Edge Assistive Report'},
        'subject': {'identifier': {'system': 'urn:multition:deidentified-encounter', 'value': external_study_ref or reference_code}},
        'issued': datetime.now(timezone.utc).isoformat(),
        'conclusion': clinical_report.get('summary', ''),
        'contained': observations,
        'result': [{'reference': f"#{obs['id']}"} for obs in observations],
        'extension': [
            {'url': 'https://multition.com/fhir/StructureDefinition/assistive-ai-disclaimer', 'valueString': clinical_report.get('safety_disclaimer') or CLINICAL_SAFETY_NOTICE},
            *note_extensions(clinical_report),
        ],
    }
