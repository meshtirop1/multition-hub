"""
Synthetic Physiological Cohort Generators (Concept-Stage / Reproducible Benchmarking Only).

Generates multi-encounter patient records with explicit `patient_id` grouping and demographic /
facility-tier metadata so patient-level train/val/test splitting and subgroup parity audits
are tested realistically without using identifiable clinical records.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass


@dataclass(frozen=True)
class ClinicalSample:
    patient_id: str
    encounter_id: str
    features: list[float]
    label: int
    sex: str
    age_group: str
    facility_tier: str


CARDIO_FEATURES = [
    'heart_rate_bpm',
    'rr_cv_pct',
    'pr_interval_ms',
    'qrs_duration_ms',
    'qtc_ms',
    'abs_st_deviation_mm',
]

METABOLIC_FEATURES = [
    'fasting_glucose_mmol',
    'hba1c_pct',
    'time_in_range_pct',
    'glycemic_cv_pct',
    'systolic_bp_mmhg',
    'bmi',
]


def _sigmoid(z: float) -> float:
    z = max(-25.0, min(25.0, z))
    return 1.0 / (1.0 + math.exp(-z))


def generate_cardio_ecg_cohort(
    *,
    num_patients: int = 420,
    encounters_per_patient: int = 2,
    seed: int = 202601,
) -> tuple[list[str], list[ClinicalSample]]:
    """Generate a synthetic multi-encounter ECG biosignal cohort with subgroup attributes."""
    rng = random.Random(seed)
    samples: list[ClinicalSample] = []
    sexes = ['F', 'M']
    age_groups = ['<45', '45-64', '65+']
    tiers = ['rural_clinic', 'county_referral', 'tertiary_hospital']

    for idx in range(num_patients):
        pid = f'SYN-ECG-PT-{idx:05d}'
        sex = sexes[idx % 2]
        age_group = age_groups[idx % 3]
        tier = tiers[idx % 3]
        # Patient-level baseline latent cardiac risk
        patient_risk_bias = rng.gauss(0.0, 0.85) + (0.35 if age_group == '65+' else 0.0)
        high_risk_patient = patient_risk_bias > 0.35

        for enc in range(encounters_per_patient):
            if high_risk_patient:
                hr = max(38.0, min(185.0, rng.gauss(108.0, 22.0)))
                rr_cv = max(1.5, min(32.0, rng.gauss(14.5, 5.2)))
                pr = max(110.0, min(280.0, rng.gauss(192.0, 26.0)))
                qrs = max(70.0, min(170.0, rng.gauss(112.0, 18.0)))
                qtc = max(360.0, min(560.0, rng.gauss(468.0, 28.0)))
                st = max(0.0, min(4.5, abs(rng.gauss(1.15, 0.65))))
            else:
                hr = max(48.0, min(125.0, rng.gauss(73.0, 11.0)))
                rr_cv = max(1.0, min(18.0, rng.gauss(5.4, 2.5)))
                pr = max(120.0, min(220.0, rng.gauss(158.0, 16.0)))
                qrs = max(72.0, min(125.0, rng.gauss(89.0, 10.0)))
                qtc = max(360.0, min(480.0, rng.gauss(412.0, 19.0)))
                st = max(0.0, min(1.8, abs(rng.gauss(0.22, 0.25))))

            # True physiological risk logit + observation noise
            logit = (
                -10.2
                + 0.032 * hr
                + 0.21 * rr_cv
                + 0.008 * pr
                + 0.019 * qrs
                + 0.011 * qtc
                + 1.35 * st
                + rng.gauss(0.0, 0.75)
            )
            label = 1 if rng.random() < _sigmoid(logit) else 0
            samples.append(
                ClinicalSample(
                    patient_id=pid,
                    encounter_id=f'{pid}-E{enc + 1}',
                    features=[round(hr, 2), round(rr_cv, 2), round(pr, 2), round(qrs, 2), round(qtc, 2), round(st, 3)],
                    label=label,
                    sex=sex,
                    age_group=age_group,
                    facility_tier=tier,
                )
            )

    return list(CARDIO_FEATURES), samples


def generate_metabolic_glycemic_cohort(
    *,
    num_patients: int = 420,
    encounters_per_patient: int = 2,
    seed: int = 202602,
) -> tuple[list[str], list[ClinicalSample]]:
    """Generate a synthetic multi-encounter glycemic/CGM & cardiometabolic risk cohort."""
    rng = random.Random(seed)
    samples: list[ClinicalSample] = []
    sexes = ['F', 'M']
    age_groups = ['<45', '45-64', '65+']
    tiers = ['rural_clinic', 'county_referral', 'tertiary_hospital']

    for idx in range(num_patients):
        pid = f'SYN-MET-PT-{idx:05d}'
        sex = sexes[idx % 2]
        age_group = age_groups[idx % 3]
        tier = tiers[idx % 3]
        elevated_patient = (rng.gauss(0.0, 0.9) + (0.25 if age_group != '<45' else -0.1)) > 0.25

        for enc in range(encounters_per_patient):
            if elevated_patient:
                fasting = max(3.0, min(18.0, rng.gauss(8.4, 2.1)))
                hba1c = max(5.2, min(13.5, rng.gauss(8.1, 1.3)))
                tir = max(15.0, min(95.0, rng.gauss(52.0, 14.0)))
                cv = max(16.0, min(62.0, rng.gauss(38.5, 7.5)))
                sbp = max(100.0, min(195.0, rng.gauss(142.0, 14.0)))
                bmi = max(18.0, min(46.0, rng.gauss(30.4, 4.2)))
            else:
                fasting = max(3.6, min(9.5, rng.gauss(5.4, 0.8)))
                hba1c = max(4.5, min(7.2, rng.gauss(5.6, 0.55)))
                tir = max(55.0, min(99.0, rng.gauss(84.0, 8.5)))
                cv = max(10.0, min(38.0, rng.gauss(22.0, 5.0)))
                sbp = max(95.0, min(155.0, rng.gauss(120.0, 11.0)))
                bmi = max(17.5, min(36.0, rng.gauss(24.2, 3.1)))

            logit = (
                -7.8
                + 0.34 * fasting
                + 0.72 * hba1c
                - 0.048 * tir
                + 0.085 * cv
                + 0.016 * sbp
                + 0.055 * bmi
                + rng.gauss(0.0, 0.7)
            )
            label = 1 if rng.random() < _sigmoid(logit) else 0
            samples.append(
                ClinicalSample(
                    patient_id=pid,
                    encounter_id=f'{pid}-E{enc + 1}',
                    features=[round(fasting, 2), round(hba1c, 2), round(tir, 1), round(cv, 1), round(sbp, 1), round(bmi, 1)],
                    label=label,
                    sex=sex,
                    age_group=age_group,
                    facility_tier=tier,
                )
            )

    return list(METABOLIC_FEATURES), samples
