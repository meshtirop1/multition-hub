"""
Multi-Modality Clinical AI Analysis, Risk Stratification & HL7 FHIR R4 Report Engine.

Provides a unified serving contract across:
  - Cardiac / ECG Biosignals (CardioAI)
  - Blood Sugar / CGM / Diabetes & Cardiometabolic Profiles (MetabolicAI)
  - Medical Scans & Chest X-Ray Triage Metadata (VisionAI)
  - Multi-Biomarker Clinical Lab & Holistic Risk Panels (Multi-Factor Risk)

Note: No trained model runs here. Every answer comes from the fixed threshold rules in this
file, so every report is labelled as a demonstration. A package cannot be sold until a trained,
validated model is loaded for it (see TRAINED_RUNTIMES and ModelPackage.sale_blockers).
"""

from __future__ import annotations

import math
import statistics
from typing import Any

from django.utils import timezone


CLINICAL_SAFETY_NOTICE = (
    'Demonstration output from fixed threshold rules. No trained or validated model produced it. '
    'It must not be used for diagnosis, triage or treatment.'
)
DEMONSTRATION_REF = 'Fixed threshold rules (demonstration, no trained model)'
DEMONSTRATION_PREFIX = 'DEMONSTRATION ONLY: '

# What answered a request, stored in the report under "engine".
ENGINE_THRESHOLD_RULES = 'threshold_rules'
ENGINE_TRAINED_MODEL = 'trained_model'

# Package codes whose trained, validated model is loaded and answers in run_model_analysis.
# Add a code only together with the code that runs its model: this set is what allows a sale.
TRAINED_RUNTIMES: frozenset[str] = frozenset()


def has_trained_runtime(package_code: str) -> bool:
    return package_code in TRAINED_RUNTIMES


def label_demonstration_report(report: dict[str, Any]) -> dict[str, Any]:
    """Copy a clinical report with the demonstration labels set. Safe to apply more than once."""
    summary = str(report.get('summary') or '').removeprefix(DEMONSTRATION_PREFIX)
    return {
        **report,
        'summary': f'{DEMONSTRATION_PREFIX}{summary}',
        'engine': ENGINE_THRESHOLD_RULES,
        'model_reference': DEMONSTRATION_REF,
        'safety_disclaimer': CLINICAL_SAFETY_NOTICE,
    }


def label_demonstration_fhir(fhir: dict[str, Any], package_name: str) -> dict[str, Any]:
    """Copy a FHIR report with the demonstration labels set. Safe to apply more than once."""
    conclusion = str(fhir.get('conclusion') or '').removeprefix(DEMONSTRATION_PREFIX)
    return {
        **fhir,
        'code': {'text': f'{package_name}: demonstration report. {DEMONSTRATION_REF}'},
        'conclusion': f'{DEMONSTRATION_PREFIX}{conclusion}',
        'contained': [
            {**obs, 'code': {'text': 'Demonstration confidence (set by rules, not calibrated)'}}
            if obs.get('id') == 'obs-confidence'
            else obs
            for obs in fhir.get('contained', [])
        ],
        'extension': [
            {
                'url': 'https://multition.com/fhir/StructureDefinition/assistive-ai-disclaimer',
                'valueString': CLINICAL_SAFETY_NOTICE,
            }
        ],
    }


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _tier_from_score(score: float) -> str:
    if score >= 0.80:
        return 'critical'
    if score >= 0.62:
        return 'high'
    if score >= 0.42:
        return 'elevated'
    if score >= 0.22:
        return 'moderate'
    return 'low'


def _safe_float(data: dict[str, Any], key: str, default: float | None = None) -> float | None:
    raw = data.get(key)
    if raw is None or raw == '':
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def analyze_ecg_payload(payload: dict[str, Any], model_ref: str) -> dict[str, Any]:
    """Analyze ECG biosignal measurements and rhythm intervals."""
    hr = _safe_float(payload, 'heart_rate_bpm', 72.0) or 72.0
    pr = _safe_float(payload, 'pr_interval_ms', 160.0) or 160.0
    qrs = _safe_float(payload, 'qrs_duration_ms', 88.0) or 88.0
    qtc = _safe_float(payload, 'qtc_ms', 410.0) or 410.0
    st_dev = _safe_float(payload, 'st_deviation_mm', 0.0) or 0.0
    rr_intervals = payload.get('rr_intervals_ms') or []
    irregular_flag = bool(payload.get('irregular_rhythm', False))

    rr_cv = 0.0
    if isinstance(rr_intervals, list) and len(rr_intervals) >= 3:
        clean_rr = [float(x) for x in rr_intervals if isinstance(x, (int, float)) and x > 200]
        if len(clean_rr) >= 3:
            mean_rr = statistics.mean(clean_rr)
            if mean_rr > 0:
                rr_cv = round((statistics.pstdev(clean_rr) / mean_rr) * 100.0, 2)
                if hr == 72.0:
                    hr = round(60000.0 / mean_rr, 1)

    factors = []
    score = 0.08

    if hr < 50:
        score += 0.22
        factors.append({'factor': 'Bradycardia', 'measured': f'{hr:.0f} BPM', 'impact': 0.22, 'direction': 'risk_up', 'detail': 'Resting ventricular rate below 50 BPM.'})
    elif hr > 110:
        contrib = min(0.30, 0.14 + (hr - 110) * 0.004)
        score += contrib
        factors.append({'factor': 'Tachycardia', 'measured': f'{hr:.0f} BPM', 'impact': round(contrib, 3), 'direction': 'risk_up', 'detail': 'Elevated heart rate above 110 BPM.'})
    else:
        factors.append({'factor': 'Ventricular Rate', 'measured': f'{hr:.0f} BPM', 'impact': 0.02, 'direction': 'neutral', 'detail': 'Within reference resting rate band (50-110 BPM).'})

    if irregular_flag or rr_cv >= 12.0:
        score += 0.30
        factors.append({'factor': 'R-R Irregularity (AFib-Style Pattern)', 'measured': f'CV {rr_cv:.1f}%' if rr_cv else 'Flagged irregular', 'impact': 0.30, 'direction': 'risk_up', 'detail': 'Beat-to-beat irregularity warrants 12-lead confirmation for atrial fibrillation.'})

    if qtc >= 470:
        contrib = 0.24 if qtc < 500 else 0.34
        score += contrib
        factors.append({'factor': 'QTc Prolongation', 'measured': f'{qtc:.0f} ms', 'impact': contrib, 'direction': 'risk_up', 'detail': 'Prolonged corrected QT interval increases ventricular arrhythmia risk.'})

    if abs(st_dev) >= 1.0:
        contrib = 0.32 if abs(st_dev) < 2.0 else 0.45
        score += contrib
        factors.append({'factor': 'ST-Segment Deviation', 'measured': f'{st_dev:+.1f} mm', 'impact': contrib, 'direction': 'risk_up', 'detail': 'Significant ST-segment shift requires urgent ischemic evaluation.'})

    if qrs >= 120:
        score += 0.16
        factors.append({'factor': 'QRS Widening', 'measured': f'{qrs:.0f} ms', 'impact': 0.16, 'direction': 'risk_up', 'detail': 'Intraventricular conduction delay (>=120 ms).'})

    if pr >= 200:
        score += 0.10
        factors.append({'factor': 'PR Interval Prolongation', 'measured': f'{pr:.0f} ms', 'impact': 0.10, 'direction': 'risk_up', 'detail': 'First-degree AV conduction delay pattern.'})

    risk_score = round(_clamp(score, 0.04, 0.98), 4)
    risk_tier = _tier_from_score(risk_score)
    confidence = round(_clamp(0.84 + (0.06 if rr_cv > 0 else 0.0) - (0.04 if len(factors) <= 1 else 0.0), 0.72, 0.95), 4)

    rhythm_label = 'Normal Sinus Pattern'
    if irregular_flag or rr_cv >= 12.0:
        rhythm_label = 'Irregularly Irregular Pattern (Suspected AFib)'
    elif abs(st_dev) >= 1.0:
        rhythm_label = 'Sinus Rhythm with ST-Segment Deviation'
    elif hr > 110:
        rhythm_label = 'Sinus Tachycardia Pattern'
    elif hr < 50:
        rhythm_label = 'Sinus Bradycardia Pattern'

    recommendations = [
        'Confirm automated interval measurements on standard 12-lead ECG tracing.',
    ]
    if risk_tier in {'high', 'critical'}:
        recommendations.insert(0, 'Prioritize immediate cardiologist or emergency physician review.')
    if irregular_flag or rr_cv >= 12.0:
        recommendations.append('Assess thromboembolic risk profile (e.g. CHA2DS2-VASc) if AFib is clinically confirmed.')
    if qtc >= 470:
        recommendations.append('Review QT-prolonging medications and serum electrolytes (K+, Mg2+).')

    return {
        'risk_score': risk_score,
        'risk_tier': risk_tier,
        'confidence_score': confidence,
        'clinical_report': {
            'summary': f'{rhythm_label} (Risk Tier: {risk_tier.upper()}, Score: {risk_score:.2f}).',
            'primary_classification': rhythm_label,
            'model_reference': model_ref,
            'metrics': {
                'heart_rate_bpm': round(hr, 1),
                'pr_interval_ms': round(pr, 1),
                'qrs_duration_ms': round(qrs, 1),
                'qtc_ms': round(qtc, 1),
                'st_deviation_mm': round(st_dev, 2),
                'rr_variability_cv_pct': rr_cv,
            },
            'risk_factors': factors,
            'uncertainty_interval': [round(_clamp(risk_score - 0.07), 3), round(_clamp(risk_score + 0.07), 3)],
            'recommended_clinical_actions': recommendations,
            'safety_disclaimer': CLINICAL_SAFETY_NOTICE,
        },
    }


def analyze_glycemic_payload(payload: dict[str, Any], model_ref: str) -> dict[str, Any]:
    """Analyze blood sugar readings (CGM / glucometer logs), HbA1c, and cardiometabolic factors."""
    unit = str(payload.get('unit', 'mmol/L')).lower()
    to_mmol = (lambda v: v / 18.0182) if 'mg' in unit else (lambda v: v)

    fasting_raw = _safe_float(payload, 'fasting_glucose_mmol')
    if fasting_raw is None:
        fasting_mg = _safe_float(payload, 'fasting_glucose_mgdl')
        fasting = (fasting_mg / 18.0182) if fasting_mg is not None else 5.6
    else:
        fasting = to_mmol(fasting_raw) if 'mg' in unit and fasting_raw > 30 else fasting_raw

    hba1c = _safe_float(payload, 'hba1c_pct', 5.8) or 5.8
    resting_hr = _safe_float(payload, 'resting_hr_bpm', 74.0) or 74.0
    systolic_bp = _safe_float(payload, 'systolic_bp_mmhg', 122.0) or 122.0
    bmi = _safe_float(payload, 'bmi', 24.5) or 24.5

    raw_series = payload.get('glucose_readings') or payload.get('glucose_readings_24h') or []
    series_mmol: list[float] = []
    if isinstance(raw_series, list):
        for item in raw_series:
            if isinstance(item, (int, float)):
                val = float(item)
                series_mmol.append(val / 18.0182 if val > 35 else val)

    if series_mmol:
        mean_mmol = statistics.mean(series_mmol)
        std_mmol = statistics.pstdev(series_mmol) if len(series_mmol) > 1 else 0.0
        cv_pct = (std_mmol / mean_mmol * 100.0) if mean_mmol > 0 else 0.0
        in_range = sum(1 for v in series_mmol if 3.9 <= v <= 10.0)
        below_range = sum(1 for v in series_mmol if v < 3.9)
        above_range = sum(1 for v in series_mmol if v > 10.0)
        tir_pct = round(in_range / len(series_mmol) * 100.0, 1)
        tbr_pct = round(below_range / len(series_mmol) * 100.0, 1)
        tar_pct = round(above_range / len(series_mmol) * 100.0, 1)
        min_mmol = min(series_mmol)
        max_mmol = max(series_mmol)
    else:
        mean_mmol = max(3.8, (fasting + (hba1c * 1.59 - 2.59)) / 2.0)
        cv_pct = max(14.0, (hba1c - 4.4) * 7.2)
        tir_pct = round(_clamp(100.0 - max(0.0, mean_mmol - 6.2) * 11.0, 20.0, 96.0), 1)
        tbr_pct = 8.0 if fasting < 4.0 else 1.5
        tar_pct = round(max(0.0, 100.0 - tir_pct - tbr_pct), 1)
        min_mmol = min(fasting, 3.6 if fasting < 4.0 else fasting - 0.6)
        max_mmol = max(fasting + 1.8, mean_mmol + 2.4)

    gmi_pct = round(3.31 + 0.02392 * (mean_mmol * 18.0182), 2)

    factors = []
    score = 0.08

    if hba1c >= 8.0:
        score += 0.34
        factors.append({'factor': 'Sustained Hyperglycemia (HbA1c)', 'measured': f'{hba1c:.1f}%', 'impact': 0.34, 'direction': 'risk_up', 'detail': 'Elevated longitudinal glycemia above 8.0%.'})
    elif hba1c >= 6.5:
        score += 0.22
        factors.append({'factor': 'Diabetic-Range HbA1c', 'measured': f'{hba1c:.1f}%', 'impact': 0.22, 'direction': 'risk_up', 'detail': 'Longitudinal HbA1c >= 6.5% warrants structured glycemic control review.'})
    elif hba1c >= 5.7:
        score += 0.11
        factors.append({'factor': 'Borderline Glycemia (Prediabetes Band)', 'measured': f'{hba1c:.1f}%', 'impact': 0.11, 'direction': 'risk_up', 'detail': 'HbA1c in 5.7-6.4% range; monitor longitudinal trajectory.'})
    else:
        factors.append({'factor': 'Longitudinal HbA1c', 'measured': f'{hba1c:.1f}%', 'impact': 0.02, 'direction': 'neutral', 'detail': 'Within normoglycemic reference range.'})

    if tbr_pct >= 4.0 or min_mmol < 3.9:
        contrib = 0.26 if min_mmol >= 3.0 else 0.38
        score += contrib
        factors.append({'factor': 'Hypoglycemia Exposure (<3.9 mmol/L)', 'measured': f'TBR {tbr_pct:.1f}% (min {min_mmol:.1f} mmol/L)', 'impact': contrib, 'direction': 'risk_up', 'detail': 'Low-glucose dips detected that mean HbA1c alone can mask.'})

    if cv_pct >= 36.0:
        score += 0.18
        factors.append({'factor': 'High Glycemic Variability (%CV)', 'measured': f'{cv_pct:.1f}%', 'impact': 0.18, 'direction': 'risk_up', 'detail': 'Coefficient of variation >= 36% indicates unstable glycemic swings.'})

    if resting_hr >= 88 or systolic_bp >= 140:
        score += 0.16
        factors.append({'factor': 'Cardiometabolic Autonomic / Vascular Load', 'measured': f'HR {resting_hr:.0f} BPM, SBP {systolic_bp:.0f} mmHg', 'impact': 0.16, 'direction': 'risk_up', 'detail': 'Elevated cardiovascular load compounding metabolic risk.'})

    if bmi >= 30.0:
        score += 0.08
        factors.append({'factor': 'Elevated BMI', 'measured': f'{bmi:.1f} kg/m2', 'impact': 0.08, 'direction': 'risk_up', 'detail': 'Metabolic syndrome risk contributor.'})

    risk_score = round(_clamp(score, 0.05, 0.98), 4)
    risk_tier = _tier_from_score(risk_score)
    confidence = round(_clamp(0.81 + (0.09 if len(series_mmol) >= 6 else 0.0), 0.75, 0.94), 4)

    recommendations = [
        'Correlate automated glycemic metrics with laboratory HbA1c and clinical medication history.',
    ]
    if tbr_pct >= 4.0 or min_mmol < 3.9:
        recommendations.insert(0, 'Review nocturnal and pre-prandial hypoglycemia safety protocol immediately.')
    if tir_pct < 70.0:
        recommendations.append('Evaluate post-prandial excursion patterns and structured lifestyle or therapy adjustments.')
    if resting_hr >= 88 or systolic_bp >= 140:
        recommendations.append('Consider paired cardiovascular screening (12-lead ECG and blood pressure review).')

    return {
        'risk_score': risk_score,
        'risk_tier': risk_tier,
        'confidence_score': confidence,
        'clinical_report': {
            'summary': (
                f'Glycemic & Cardiometabolic Assessment: TIR {tir_pct:.1f}%, Mean {mean_mmol:.1f} mmol/L '
                f'({mean_mmol * 18.0182:.0f} mg/dL), Risk Tier {risk_tier.upper()}.'
            ),
            'primary_classification': (
                'Hypoglycemia Alert Pattern'
                if min_mmol < 3.5
                else 'Unstable / Elevated Cardiometabolic Risk'
                if risk_tier in {'high', 'critical'}
                else 'Borderline Glycemic Instability'
                if risk_tier == 'elevated'
                else 'Target-Range Glycemic Profile'
            ),
            'model_reference': model_ref,
            'metrics': {
                'time_in_range_pct': tir_pct,
                'time_below_range_pct': tbr_pct,
                'time_above_range_pct': tar_pct,
                'mean_glucose_mmol_l': round(mean_mmol, 2),
                'mean_glucose_mg_dl': round(mean_mmol * 18.0182, 1),
                'estimated_gmi_pct': gmi_pct,
                'glycemic_variability_cv_pct': round(cv_pct, 1),
                'fasting_glucose_mmol_l': round(fasting, 2),
                'hba1c_pct': round(hba1c, 1),
                'readings_analyzed': len(series_mmol),
            },
            'risk_factors': factors,
            'uncertainty_interval': [round(_clamp(risk_score - 0.06), 3), round(_clamp(risk_score + 0.06), 3)],
            'recommended_clinical_actions': recommendations,
            'safety_disclaimer': CLINICAL_SAFETY_NOTICE,
        },
    }


def analyze_imaging_payload(payload: dict[str, Any], model_ref: str) -> dict[str, Any]:
    """Analyze X-ray / CT / MRI / Ultrasound structured features and triage priority."""
    scan_type = str(payload.get('scan_type', 'Chest X-Ray (PA)')).strip() or 'Chest X-Ray (PA)'
    ctr = _safe_float(payload, 'cardiothoracic_ratio', 0.46) or 0.46
    opacity_prob = _safe_float(payload, 'pulmonary_opacity_score', 0.12) or 0.12
    effusion_prob = _safe_float(payload, 'pleural_effusion_score', 0.05) or 0.05
    pneumothorax_prob = _safe_float(payload, 'pneumothorax_score', 0.02) or 0.02
    nodule_mm = _safe_float(payload, 'suspicious_nodule_mm', 0.0) or 0.0
    snr_db = _safe_float(payload, 'image_quality_snr_db', 26.0) or 26.0

    factors = []
    score = 0.07

    quality_ok = snr_db >= 16.0
    if not quality_ok:
        factors.append({'factor': 'Image Quality Gate Warning', 'measured': f'SNR {snr_db:.1f} dB', 'impact': 0.12, 'direction': 'quality_warn', 'detail': 'Low signal-to-noise ratio; repeat acquisition or manual radiologist verification advised.'})

    if pneumothorax_prob >= 0.45:
        contrib = _clamp(pneumothorax_prob * 0.72, 0.35, 0.70)
        score += contrib
        factors.append({'factor': 'Pneumothorax Triage Signal', 'measured': f'p={pneumothorax_prob:.2f}', 'impact': round(contrib, 3), 'direction': 'risk_up', 'detail': 'Urgent pleural line/lucency pattern flagged for immediate radiologist review.'})

    if opacity_prob >= 0.40:
        contrib = _clamp(opacity_prob * 0.45, 0.18, 0.42)
        score += contrib
        factors.append({'factor': 'Pulmonary Opacity / Consolidation', 'measured': f'p={opacity_prob:.2f}', 'impact': round(contrib, 3), 'direction': 'risk_up', 'detail': 'Parenchymal opacity signal consistent with infectious, edematous, or inflammatory change.'})

    if ctr > 0.50:
        contrib = 0.18 if ctr < 0.56 else 0.28
        score += contrib
        factors.append({'factor': 'Cardiomegaly Indicator (CTR > 0.50)', 'measured': f'CTR {ctr:.2f}', 'impact': contrib, 'direction': 'risk_up', 'detail': 'Enlarged cardiothoracic ratio on frontal radiograph.'})

    if effusion_prob >= 0.35:
        contrib = _clamp(effusion_prob * 0.36, 0.14, 0.34)
        score += contrib
        factors.append({'factor': 'Pleural Effusion Signal', 'measured': f'p={effusion_prob:.2f}', 'impact': round(contrib, 3), 'direction': 'risk_up', 'detail': 'Costophrenic blunting or dependent fluid signature.'})

    if nodule_mm >= 6.0:
        contrib = 0.22 if nodule_mm < 15.0 else 0.36
        score += contrib
        factors.append({'factor': 'Focal Nodule / Mass Measurement', 'measured': f'{nodule_mm:.1f} mm', 'impact': contrib, 'direction': 'risk_up', 'detail': 'Focal lesion >= 6 mm flagged for Fleischner-guided follow-up assessment.'})

    if not factors:
        factors.append({'factor': 'No High-Priority Acute Triage Signals', 'measured': f'CTR {ctr:.2f}', 'impact': 0.02, 'direction': 'neutral', 'detail': 'Scan features fall within routine review priority.'})

    risk_score = round(_clamp(score, 0.04, 0.99), 4)
    risk_tier = _tier_from_score(risk_score)
    confidence = round(_clamp((0.88 if quality_ok else 0.64) - abs(0.5 - risk_score) * 0.05, 0.58, 0.94), 4)

    recommendations = ['Deliver structured DICOM SR overlay into hospital PACS worklist for radiologist sign-off.']
    if risk_tier in {'high', 'critical'}:
        recommendations.insert(0, 'Elevate study to STAT / urgent radiology worklist queue.')
    if not quality_ok:
        recommendations.append('Verify image exposure and positioning before clinical reliance.')

    return {
        'risk_score': risk_score,
        'risk_tier': risk_tier,
        'confidence_score': confidence,
        'clinical_report': {
            'summary': f'{scan_type} Triage Assessment: Priority {risk_tier.upper()} (Score {risk_score:.2f}, Quality {"PASS" if quality_ok else "WARN"}).',
            'primary_classification': f'{scan_type} - {risk_tier.upper()} Triage Priority',
            'model_reference': model_ref,
            'metrics': {
                'scan_type': scan_type,
                'cardiothoracic_ratio': round(ctr, 3),
                'pulmonary_opacity_score': round(opacity_prob, 3),
                'pleural_effusion_score': round(effusion_prob, 3),
                'pneumothorax_score': round(pneumothorax_prob, 3),
                'suspicious_nodule_mm': round(nodule_mm, 1),
                'image_quality_snr_db': round(snr_db, 1),
                'quality_gate_passed': quality_ok,
            },
            'risk_factors': factors,
            'uncertainty_interval': [round(_clamp(risk_score - 0.08), 3), round(_clamp(risk_score + 0.08), 3)],
            'recommended_clinical_actions': recommendations,
            'safety_disclaimer': CLINICAL_SAFETY_NOTICE,
        },
    }


def analyze_multifactor_lab_payload(payload: dict[str, Any], model_ref: str) -> dict[str, Any]:
    """Analyze multi-biomarker clinical lab panels & vitals into a holistic multi-factor risk report."""
    egfr = _safe_float(payload, 'egfr_ml_min', 92.0) or 92.0
    ldl = _safe_float(payload, 'ldl_mmol_l', 2.8) or 2.8
    crp = _safe_float(payload, 'crp_mg_l', 2.2) or 2.2
    hba1c = _safe_float(payload, 'hba1c_pct', 5.6) or 5.6
    spo2 = _safe_float(payload, 'spo2_pct', 98.0) or 98.0
    systolic_bp = _safe_float(payload, 'systolic_bp_mmhg', 120.0) or 120.0

    factors = []
    score = 0.06

    if spo2 < 93.0:
        contrib = 0.42 if spo2 < 90.0 else 0.26
        score += contrib
        factors.append({'factor': 'Hypoxemia (Low SpO2)', 'measured': f'{spo2:.0f}%', 'impact': contrib, 'direction': 'risk_up', 'detail': 'Oxygen saturation below 93% requires urgent clinical evaluation.'})
    if egfr < 60.0:
        contrib = 0.24 if egfr >= 30.0 else 0.38
        score += contrib
        factors.append({'factor': 'Reduced Renal Filtration (eGFR)', 'measured': f'{egfr:.0f} mL/min/1.73m2', 'impact': contrib, 'direction': 'risk_up', 'detail': 'Chronic or acute kidney function impairment indicator.'})
    if crp >= 10.0:
        contrib = min(0.28, 0.14 + math.log10(max(10.0, crp)) * 0.06)
        score += contrib
        factors.append({'factor': 'Systemic Inflammation (CRP)', 'measured': f'{crp:.1f} mg/L', 'impact': round(contrib, 3), 'direction': 'risk_up', 'detail': 'Elevated C-reactive protein suggests active inflammatory or infectious process.'})
    if ldl >= 4.1:
        score += 0.15
        factors.append({'factor': 'Atherogenic Lipid Burden (LDL)', 'measured': f'{ldl:.1f} mmol/L', 'impact': 0.15, 'direction': 'risk_up', 'detail': 'Elevated LDL cholesterol contributes to longitudinal atherosclerotic risk.'})
    if hba1c >= 6.5:
        score += 0.18
        factors.append({'factor': 'Glycemic Elevation (HbA1c)', 'measured': f'{hba1c:.1f}%', 'impact': 0.18, 'direction': 'risk_up', 'detail': 'Diabetic-range HbA1c.'})
    if systolic_bp >= 145.0:
        score += 0.16
        factors.append({'factor': 'Hypertensive Blood Pressure', 'measured': f'{systolic_bp:.0f} mmHg', 'impact': 0.16, 'direction': 'risk_up', 'detail': 'Elevated systolic pressure.'})

    if not factors:
        factors.append({'factor': 'Biomarkers Within Reference Ranges', 'measured': f'eGFR {egfr:.0f}, SpO2 {spo2:.0f}%', 'impact': 0.02, 'direction': 'neutral', 'detail': 'No acute multi-organ risk flags triggered.'})

    risk_score = round(_clamp(score, 0.04, 0.98), 4)
    risk_tier = _tier_from_score(risk_score)
    confidence = 0.86

    return {
        'risk_score': risk_score,
        'risk_tier': risk_tier,
        'confidence_score': confidence,
        'clinical_report': {
            'summary': f'Multi-Factor Clinical Panel Stratification: {risk_tier.upper()} Risk (Score {risk_score:.2f}).',
            'primary_classification': f'Multi-Factor Risk Profile ({risk_tier.upper()})',
            'model_reference': model_ref,
            'metrics': {
                'egfr_ml_min': round(egfr, 1),
                'ldl_mmol_l': round(ldl, 2),
                'crp_mg_l': round(crp, 1),
                'hba1c_pct': round(hba1c, 1),
                'spo2_pct': round(spo2, 1),
                'systolic_bp_mmhg': round(systolic_bp, 1),
            },
            'risk_factors': factors,
            'uncertainty_interval': [round(_clamp(risk_score - 0.07), 3), round(_clamp(risk_score + 0.07), 3)],
            'recommended_clinical_actions': [
                'Review individual biomarker drivers alongside longitudinal lab trends.',
                'Prioritize acute vitals stabilization first whenever SpO2 or hemodynamic flags are present.',
            ],
            'safety_disclaimer': CLINICAL_SAFETY_NOTICE,
        },
    }


SUPPORTED_MODALITIES: frozenset[str] = frozenset({
    'ecg_biosignal',
    'glycemic_metabolic',
    'chest_xray_dicom',
    'clinical_lab_panel',
    'multimodal_risk',
})


class UnsupportedModalityError(ValueError):
    """Raised when an analysis request names a modality this engine does not support."""


def validate_modality(modality: Any) -> str:
    """Return a supported modality name or raise UnsupportedModalityError."""
    supported = ', '.join(sorted(SUPPORTED_MODALITIES))
    if not isinstance(modality, str) or not modality.strip():
        raise UnsupportedModalityError(f'Modality is required. Supported modalities: {supported}.')
    if modality not in SUPPORTED_MODALITIES:
        raise UnsupportedModalityError(
            f'Unsupported modality "{modality}". Supported modalities: {supported}.'
        )
    return modality


def run_model_analysis(modality: str, payload: dict[str, Any], model_ref: str) -> dict[str, Any]:
    """
    Answer from the threshold rules for this modality.

    ``model_ref`` names the package's registered model. That model did not produce the answer, so the
    report says "demonstration" instead of repeating the name.
    """
    validated = validate_modality(modality)
    if validated == 'ecg_biosignal':
        result = analyze_ecg_payload(payload, model_ref)
    elif validated == 'glycemic_metabolic':
        result = analyze_glycemic_payload(payload, model_ref)
    elif validated == 'chest_xray_dicom':
        result = analyze_imaging_payload(payload, model_ref)
    elif validated in {'clinical_lab_panel', 'multimodal_risk'}:
        result = analyze_multifactor_lab_payload(payload, model_ref)
    else:  # pragma: no cover
        raise UnsupportedModalityError(f'Unsupported modality "{validated}".')
    result['clinical_report'] = label_demonstration_report(result['clinical_report'])
    return result


def build_fhir_diagnostic_report(
    *,
    reference_code: str,
    external_study_ref: str,
    package_name: str,
    model_ref: str,
    modality: str,
    risk_score: float,
    risk_tier: str,
    confidence_score: float,
    clinical_report: dict[str, Any],
) -> dict[str, Any]:
    """Generate an HL7 FHIR R4 DiagnosticReport ready for hospital EMR/HMIS ingestion."""
    issued_iso = timezone.now().isoformat()
    observations = [
        {
            'resourceType': 'Observation',
            'id': 'obs-risk-score',
            'status': 'preliminary',
            'code': {'text': f'{package_name} Composite Risk Score'},
            'valueQuantity': {'value': risk_score, 'unit': 'probability', 'system': 'http://unitsofmeasure.org'},
            'interpretation': [{'text': risk_tier.upper()}],
        },
        {
            'resourceType': 'Observation',
            'id': 'obs-confidence',
            'status': 'preliminary',
            'code': {'text': 'Model Confidence'},
            'valueQuantity': {'value': confidence_score, 'unit': 'probability'},
        },
    ]

    for idx, factor in enumerate(clinical_report.get('risk_factors', []), start=1):
        observations.append(
            {
                'resourceType': 'Observation',
                'id': f'obs-factor-{idx}',
                'status': 'preliminary',
                'code': {'text': factor.get('factor', 'Clinical Factor')},
                'valueString': f"{factor.get('measured', '')} (impact {factor.get('impact', 0)})",
                'note': [{'text': factor.get('detail', '')}],
            }
        )

    report = {
        'resourceType': 'DiagnosticReport',
        'id': reference_code,
        'status': 'preliminary',
        'category': [
            {
                'coding': [
                    {
                        'system': 'http://terminology.hl7.org/CodeSystem/v2-0074',
                        'code': 'RAD' if modality == 'chest_xray_dicom' else 'LAB',
                        'display': modality,
                    }
                ]
            }
        ],
        'code': {
            'text': f'{package_name} ({model_ref}) Assistive Analysis Report',
        },
        'subject': {
            'identifier': {
                'system': 'urn:multition:deidentified-encounter',
                'value': external_study_ref or reference_code,
            }
        },
        'issued': issued_iso,
        'conclusion': clinical_report.get('summary', ''),
        'contained': observations,
        'result': [{'reference': f"#{obs['id']}"} for obs in observations],
        'extension': [
            {
                'url': 'https://multition.com/fhir/StructureDefinition/assistive-ai-disclaimer',
                'valueString': clinical_report.get('safety_disclaimer') or CLINICAL_SAFETY_NOTICE,
            }
        ],
    }
    if clinical_report.get('engine') != ENGINE_TRAINED_MODEL:
        report = label_demonstration_fhir(report, package_name)
    return report


# Only these parts of a report are stored. A new report field stays out of the database until it is
# listed here, so a reading cannot be stored by accident.
STORED_REPORT_FIELDS = (
    'engine',
    'model_reference',
    'uncertainty_interval',
    'recommended_clinical_actions',
    'safety_disclaimer',
)
STORED_FACTOR_FIELDS = ('factor', 'impact', 'direction', 'detail')
STORED_IMPACT_BANDS = frozenset({'low', 'moderate', 'high'})


def bucket_impact(value: Any) -> str:
    """Coarsen a factor impact weight to a broad band so stored reports cannot reveal exact readings."""
    if isinstance(value, str) and value in STORED_IMPACT_BANDS:
        return value
    try:
        magnitude = abs(float(value))
    except (TypeError, ValueError):
        return 'low'
    if magnitude >= 0.30:
        return 'high'
    if magnitude >= 0.15:
        return 'moderate'
    return 'low'


def strip_echoed_inputs(
    clinical_report: dict[str, Any],
    fhir: dict[str, Any],
    *,
    risk_tier: str,
    risk_score: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Copy a report for storage without the readings it repeats back from the client.

    What is stored keeps the conclusion and which factors counted. It leaves out the metrics, each
    factor's measured value, any reading quoted in the summary, and the client's own scan label, and
    reduces each factor's numeric impact to a broad band (low, moderate, high).
    """
    if not clinical_report:
        return {}, {}

    classification = clinical_report.get('primary_classification', '')
    scan_type = (clinical_report.get('metrics') or {}).get('scan_type')
    if scan_type:
        classification = classification.replace(scan_type, 'Scan', 1)
    summary = f'{classification} (Risk Tier: {risk_tier.upper()}, Score: {risk_score:.2f}).'

    report = {key: clinical_report[key] for key in STORED_REPORT_FIELDS if key in clinical_report}
    report['primary_classification'] = classification
    report['summary'] = summary
    report['risk_factors'] = [
        {
            key: bucket_impact(factor[key]) if key == 'impact' else factor[key]
            for key in STORED_FACTOR_FIELDS
            if key in factor
        }
        for factor in clinical_report.get('risk_factors', [])
    ]

    stored_fhir = dict(fhir)
    if stored_fhir:
        stored_fhir['conclusion'] = summary
        stored_fhir['contained'] = [
            {key: value for key, value in obs.items() if key != 'valueString'} for obs in fhir.get('contained', [])
        ]
    return report, stored_fhir
