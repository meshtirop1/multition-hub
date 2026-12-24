"""
Clinical Model Evaluation, Calibration (ECE & Brier), Bootstrap Confidence Intervals,
and Subgroup Fairness/Parity Audit Suite.
"""

from __future__ import annotations

import random
from typing import Any

from ml_pipelines.cohort import ClinicalSample
from ml_pipelines.trainer import TrainedLogisticModel


def compute_roc_auc(probs: list[float], labels: list[int]) -> float:
    """Exact ROC-AUC via trapezoidal integration over sorted probability scores."""
    pos = sum(labels)
    neg = len(labels) - pos
    if pos == 0 or neg == 0:
        return 0.5
    pairs = sorted(zip(probs, labels), key=lambda x: x[0], reverse=True)
    tp = 0
    fp = 0
    prev_tpr = 0.0
    prev_fpr = 0.0
    auc = 0.0
    for _score, y in pairs:
        if y == 1:
            tp += 1
        else:
            fp += 1
        tpr = tp / pos
        fpr = fp / neg
        auc += (fpr - prev_fpr) * (tpr + prev_tpr) / 2.0
        prev_tpr, prev_fpr = tpr, fpr
    return round(auc, 4)


def compute_pr_auc(probs: list[float], labels: list[int]) -> float:
    """Average precision (area under Precision-Recall curve)."""
    pos = sum(labels)
    if pos == 0:
        return 0.0
    pairs = sorted(zip(probs, labels), key=lambda x: x[0], reverse=True)
    tp = 0
    fp = 0
    ap = 0.0
    for _score, y in pairs:
        if y == 1:
            tp += 1
            ap += tp / (tp + fp)
        else:
            fp += 1
    return round(ap / pos, 4)


def compute_classification_metrics(probs: list[float], labels: list[int], threshold: float) -> dict[str, float]:
    tp = sum(1 for p, y in zip(probs, labels) if p >= threshold and y == 1)
    tn = sum(1 for p, y in zip(probs, labels) if p < threshold and y == 0)
    fp = sum(1 for p, y in zip(probs, labels) if p >= threshold and y == 0)
    fn = sum(1 for p, y in zip(probs, labels) if p < threshold and y == 1)

    sensitivity = tp / max(1, tp + fn)
    specificity = tn / max(1, tn + fp)
    precision = tp / max(1, tp + fp)
    f1 = (2.0 * precision * sensitivity / (precision + sensitivity)) if (precision + sensitivity) > 0 else 0.0
    brier = sum((p - y) ** 2 for p, y in zip(probs, labels)) / max(1, len(labels))
    ece = compute_ece(probs, labels, n_bins=10)

    return {
        'roc_auc': compute_roc_auc(probs, labels),
        'pr_auc': compute_pr_auc(probs, labels),
        'sensitivity': round(sensitivity, 4),
        'specificity': round(specificity, 4),
        'f1_score': round(f1, 4),
        'brier_score': round(brier, 4),
        'ece_calibration': round(ece, 4),
        'tp': tp,
        'tn': tn,
        'fp': fp,
        'fn': fn,
    }


def compute_ece(probs: list[float], labels: list[int], n_bins: int = 10) -> float:
    """Expected Calibration Error across equal-width probability bins."""
    n = len(probs)
    if n == 0:
        return 0.0
    ece = 0.0
    for b in range(n_bins):
        low = b / n_bins
        high = (b + 1) / n_bins
        idxs = [
            i for i, p in enumerate(probs)
            if (low <= p < high) or (b == n_bins - 1 and p == 1.0)
        ]
        if not idxs:
            continue
        avg_conf = sum(probs[i] for i in idxs) / len(idxs)
        avg_acc = sum(labels[i] for i in idxs) / len(idxs)
        ece += (len(idxs) / n) * abs(avg_conf - avg_acc)
    return ece


def bootstrap_auc_ci(probs: list[float], labels: list[int], *, n_boot: int = 200, seed: int = 99) -> tuple[float, float]:
    rng = random.Random(seed)
    n = len(probs)
    aucs: list[float] = []
    for _ in range(n_boot):
        idxs = [rng.randrange(n) for _ in range(n)]
        b_probs = [probs[i] for i in idxs]
        b_labels = [labels[i] for i in idxs]
        if 0 < sum(b_labels) < n:
            aucs.append(compute_roc_auc(b_probs, b_labels))
    aucs.sort()
    if not aucs:
        return 0.5, 0.5
    lo = aucs[int(0.025 * len(aucs))]
    hi = aucs[min(len(aucs) - 1, int(0.975 * len(aucs)))]
    return round(lo, 4), round(hi, 4)


def evaluate_model_on_test(
    model: TrainedLogisticModel,
    test_samples: list[ClinicalSample],
    *,
    max_subgroup_auc_gap: float = 0.12,
) -> dict[str, Any]:
    """Run full held-out test evaluation including calibration, bootstrap CI, and demographic/site subgroup audit."""
    probs = [model.predict_proba(s.features) for s in test_samples]
    labels = [s.label for s in test_samples]
    overall = compute_classification_metrics(probs, labels, model.decision_threshold)
    ci_low, ci_high = bootstrap_auc_ci(probs, labels)

    subgroup_breakdown: dict[str, dict[str, dict[str, float | int]]] = {}
    max_gap = 0.0

    for attr in ('sex', 'age_group', 'facility_tier'):
        buckets: dict[str, list[tuple[float, int]]] = {}
        for s, p in zip(test_samples, probs):
            key = getattr(s, attr)
            buckets.setdefault(key, []).append((p, s.label))

        attr_results: dict[str, dict[str, float | int]] = {}
        aucs_in_attr: list[float] = []
        for bucket_name, pairs in sorted(buckets.items()):
            b_probs = [x[0] for x in pairs]
            b_labels = [x[1] for x in pairs]
            b_metrics = compute_classification_metrics(b_probs, b_labels, model.decision_threshold)
            attr_results[bucket_name] = {
                'n': len(pairs),
                'prevalence': round(sum(b_labels) / max(1, len(b_labels)), 3),
                'roc_auc': b_metrics['roc_auc'],
                'sensitivity': b_metrics['sensitivity'],
                'specificity': b_metrics['specificity'],
                'ece_calibration': b_metrics['ece_calibration'],
            }
            aucs_in_attr.append(b_metrics['roc_auc'])

        if len(aucs_in_attr) >= 2:
            gap = round(max(aucs_in_attr) - min(aucs_in_attr), 4)
            max_gap = max(max_gap, gap)
        subgroup_breakdown[attr] = attr_results

    subgroup_passed = max_gap <= max_subgroup_auc_gap

    return {
        'model_id': model.model_id,
        'package_code': model.package_code,
        'version': model.version,
        'test_samples': len(test_samples),
        'unique_test_patients': len({s.patient_id for s in test_samples}),
        'decision_threshold': model.decision_threshold,
        'calibration_temperature': model.calibration_temperature,
        'overall': overall,
        'roc_auc_95ci': [ci_low, ci_high],
        'subgroup_breakdown': subgroup_breakdown,
        'max_subgroup_auroc_gap': round(max_gap, 4),
        'subgroup_audit_passed': subgroup_passed,
    }
