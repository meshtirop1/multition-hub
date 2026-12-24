"""
Patient-Level Stratified Splitting, Standardization, L2-Regularized Logistic Training,
and Validation-Set Temperature Calibration (zero external dependencies, 100% deterministic).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from ml_pipelines.cohort import ClinicalSample


@dataclass
class TrainedLogisticModel:
    model_id: str
    package_code: str
    version: str
    feature_names: list[str]
    feature_means: list[float]
    feature_stds: list[float]
    weights: list[float]
    bias: float
    calibration_temperature: float
    decision_threshold: float

    def predict_logit(self, features: list[float]) -> float:
        z = self.bias
        for x, mean, std, w in zip(features, self.feature_means, self.feature_stds, self.weights):
            z += ((x - mean) / std) * w
        return z

    def predict_proba(self, features: list[float]) -> float:
        z = self.predict_logit(features) / max(0.05, self.calibration_temperature)
        z = max(-30.0, min(30.0, z))
        return 1.0 / (1.0 + math.exp(-z))

    def to_bundle_dict(self) -> dict:
        return {
            'schema': 'multition-ml-bundle-v1',
            'model_id': self.model_id,
            'package_code': self.package_code,
            'version': self.version,
            'architecture': 'Standardized L2-Regularized Logistic Regression + Temperature Calibration',
            'feature_names': self.feature_names,
            'feature_means': [round(v, 6) for v in self.feature_means],
            'feature_stds': [round(v, 6) for v in self.feature_stds],
            'weights': [round(v, 6) for v in self.weights],
            'bias': round(self.bias, 6),
            'calibration_temperature': round(self.calibration_temperature, 6),
            'decision_threshold': round(self.decision_threshold, 4),
        }


def patient_level_stratified_split(
    samples: list[ClinicalSample],
    *,
    train_ratio: float = 0.60,
    val_ratio: float = 0.20,
    seed: int = 42,
) -> tuple[list[ClinicalSample], list[ClinicalSample], list[ClinicalSample]]:
    """
    Split encounters strictly by unique `patient_id` stratified by patient majority label.
    Guarantees zero patient overlap across train, validation, and held-out test splits.
    """
    by_patient: dict[str, list[ClinicalSample]] = {}
    for s in samples:
        by_patient.setdefault(s.patient_id, []).append(s)

    pos_pids: list[str] = []
    neg_pids: list[str] = []
    for pid, rows in sorted(by_patient.items()):
        if sum(r.label for r in rows) * 2 >= len(rows):
            pos_pids.append(pid)
        else:
            neg_pids.append(pid)

    rng = random.Random(seed)
    rng.shuffle(pos_pids)
    rng.shuffle(neg_pids)

    train_pids, val_pids, test_pids = set(), set(), set()
    for group in (pos_pids, neg_pids):
        n = len(group)
        n_train = max(1, int(round(n * train_ratio)))
        n_val = max(1, int(round(n * val_ratio)))
        train_pids.update(group[:n_train])
        val_pids.update(group[n_train : n_train + n_val])
        test_pids.update(group[n_train + n_val :])

    assert_zero_patient_leakage(train_pids, val_pids, test_pids)

    train = [s for s in samples if s.patient_id in train_pids]
    val = [s for s in samples if s.patient_id in val_pids]
    test = [s for s in samples if s.patient_id in test_pids]
    return train, val, test


def assert_zero_patient_leakage(train_pids: set[str], val_pids: set[str], test_pids: set[str]) -> None:
    if (train_pids & val_pids) or (train_pids & test_pids) or (val_pids & test_pids):
        raise AssertionError('Patient-level data leakage detected between train, val, and test splits!')


def _sigmoid(z: float) -> float:
    z = max(-30.0, min(30.0, z))
    return 1.0 / (1.0 + math.exp(-z))


def fit_standardizer(samples: list[ClinicalSample]) -> tuple[list[float], list[float]]:
    n_features = len(samples[0].features)
    n = len(samples)
    means = [sum(s.features[j] for s in samples) / n for j in range(n_features)]
    stds = []
    for j in range(n_features):
        var = sum((s.features[j] - means[j]) ** 2 for s in samples) / max(1, n)
        stds.append(max(1e-6, math.sqrt(var)))
    return means, stds


def optimize_temperature(logits: list[float], labels: list[int]) -> float:
    """Grid-search temperature T in [0.4, 3.0] minimizing validation negative log-likelihood (NLL)."""
    best_t = 1.0
    best_nll = float('inf')
    for step in range(40, 301, 5):
        t = step / 100.0
        nll = 0.0
        for z, y in zip(logits, labels):
            p = _sigmoid(z / t)
            p = max(1e-7, min(1.0 - 1e-7, p))
            nll -= (y * math.log(p) + (1 - y) * math.log(1.0 - p))
        nll /= max(1, len(labels))
        if nll < best_nll:
            best_nll = nll
            best_t = t
    return best_t


def select_youden_threshold(probs: list[float], labels: list[int]) -> float:
    """Select operating threshold on validation split maximizing Youden's J = sensitivity + specificity - 1."""
    best_thresh = 0.5
    best_j = -2.0
    total_pos = sum(labels)
    total_neg = len(labels) - total_pos
    if total_pos == 0 or total_neg == 0:
        return 0.5

    for step in range(15, 86, 2):
        th = step / 100.0
        tp = sum(1 for p, y in zip(probs, labels) if p >= th and y == 1)
        tn = sum(1 for p, y in zip(probs, labels) if p < th and y == 0)
        sens = tp / total_pos
        spec = tn / total_neg
        j = sens + spec - 1.0
        if j > best_j:
            best_j = j
            best_thresh = th
    return best_thresh


def train_logistic_model(
    *,
    model_id: str,
    package_code: str,
    version: str,
    feature_names: list[str],
    train_samples: list[ClinicalSample],
    val_samples: list[ClinicalSample],
    l2_lambda: float = 0.015,
    learning_rate: float = 0.18,
    epochs: int = 450,
) -> TrainedLogisticModel:
    """Fit standardized L2 logistic regression on train split and calibrate temperature on val split."""
    means, stds = fit_standardizer(train_samples)
    d = len(feature_names)
    n = len(train_samples)

    x_train = [[(s.features[j] - means[j]) / stds[j] for j in range(d)] for s in train_samples]
    y_train = [s.label for s in train_samples]

    weights = [0.0] * d
    bias = 0.0
    vel_w = [0.0] * d
    vel_b = 0.0
    momentum = 0.85

    for epoch in range(epochs):
        lr = learning_rate / (1.0 + 0.002 * epoch)
        grad_w = [0.0] * d
        grad_b = 0.0
        for row, y in zip(x_train, y_train):
            z = bias + sum(w * x for w, x in zip(weights, row))
            err = _sigmoid(z) - y
            grad_b += err
            for j in range(d):
                grad_w[j] += err * row[j]

        grad_b /= n
        for j in range(d):
            grad_w[j] = (grad_w[j] / n) + l2_lambda * weights[j]
            vel_w[j] = momentum * vel_w[j] - lr * grad_w[j]
            weights[j] += vel_w[j]
        vel_b = momentum * vel_b - lr * grad_b
        bias += vel_b

    # Temperature calibration & threshold selection strictly on validation split
    val_logits = [
        bias + sum(weights[j] * ((s.features[j] - means[j]) / stds[j]) for j in range(d))
        for s in val_samples
    ]
    val_labels = [s.label for s in val_samples]
    temp = optimize_temperature(val_logits, val_labels)
    val_probs = [_sigmoid(z / temp) for z in val_logits]
    threshold = select_youden_threshold(val_probs, val_labels)

    return TrainedLogisticModel(
        model_id=model_id,
        package_code=package_code,
        version=version,
        feature_names=feature_names,
        feature_means=means,
        feature_stds=stds,
        weights=weights,
        bias=bias,
        calibration_temperature=temp,
        decision_threshold=threshold,
    )
