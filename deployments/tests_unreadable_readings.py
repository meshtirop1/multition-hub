"""
A reading that cannot be read is refused and never replaced by a normal one, and a reading that was
not sent is never shown as measured. Every rule is checked on the hosted engine and on the edge.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib import error as urllib_error
from urllib import request as urllib_request

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

import deployments.readings as hosted_readings
import multition_edge.readings as edge_readings
from accounts.models import AuditEvent
from deployments.engine import (
    build_fhir_diagnostic_report,
    label_demonstration_fhir,
    run_model_analysis,
    strip_echoed_inputs,
)
from deployments.models import DeploymentApiKey, InferenceJob
from deployments.tasks import execute_inference_job, queue_inference_job
from deployments.tests_not_for_sale import make_sellable
from deployments.tests_payload_privacy import PayloadPrivacyTestCase
from deployments.views import SANDBOX_PRESETS
from multition_edge.engine import PACKAGE_MODALITY_MAP, LocalModelRuntime
from multition_edge.server import EdgeServerConfig, create_edge_server
from multition_edge.telemetry import OfflineTelemetryQueue

COMPLETE = {modality: preset['sample_payload'] for modality, preset in SANDBOX_PRESETS.items()}
COMPLETE['multimodal_risk'] = COMPLETE['clinical_lab_panel']
EDGE_PACKAGES = {modality: code for code, modality in PACKAGE_MODALITY_MAP.items()}
FIRST_READING = {
    'ecg_biosignal': 'heart_rate_bpm',
    'glycemic_metabolic': 'hba1c_pct',
    'chest_xray_dicom': 'cardiothoracic_ratio',
    'clinical_lab_panel': 'spo2_pct',
    'multimodal_risk': 'spo2_pct',
}
NOT_NUMBERS = (
    'ZEBRA', '', ' ', 'nan', 'NaN', 'inf', '-Infinity', '1_0', '7,4', float('nan'), float('inf'), float('-inf'),
    True, False, [], [72], {}, {'value': 72}, 10**400,
)  # fmt: skip
# Zero is a real value for these, and impossible for every other number.
ZERO_IS_POSSIBLE = {
    'st_deviation_mm', 'pulmonary_opacity_score', 'pleural_effusion_score', 'pneumothorax_score',
    'suspicious_nodule_mm', 'image_quality_snr_db', 'egfr_ml_min', 'ldl_mmol_l', 'crp_mg_l',
}  # fmt: skip


def hosted(modality: str, payload: dict) -> dict:
    result = run_model_analysis(modality, payload, 'model v1')
    result['fhir_diagnostic_report'] = build_fhir_diagnostic_report(
        reference_code='REF',
        external_study_ref='',
        package_name='Package',
        model_ref='model v1',
        modality=modality,
        risk_score=result['risk_score'],
        risk_tier=result['risk_tier'],
        confidence_score=result['confidence_score'],
        clinical_report=result['clinical_report'],
    )
    return result


def edge(modality: str, payload: dict) -> dict:
    return LocalModelRuntime().run_inference(
        package_code=EDGE_PACKAGES.get(modality, 'PKG-CUSTOM'), modality=modality, payload=payload
    )


ENGINES = {
    'hosted': (hosted, hosted_readings.ReadingsRefused),
    'edge': (edge, edge_readings.ReadingsRefused),
}


def numbers(modality: str, kind: str = 'Number') -> dict:
    return {name: rule for name, rule in hosted_readings.READINGS[modality].items() if type(rule).__name__ == kind}


def everything_said(result: dict) -> str:
    return json.dumps([result['clinical_report'], result['fhir_diagnostic_report']])


class EngineReadingsTestCase(SimpleTestCase):
    def on_both(self):
        return list(ENGINES.values())

    def assertRefused(self, modality, payload, *fields):
        """Refused by both engines, with the same words, naming the fields and no value."""
        messages = set()
        for name, (run, refused) in ENGINES.items():
            with self.subTest(engine=name, modality=modality, fields=fields):
                with self.assertRaises(refused) as ctx:
                    run(modality, payload)
                self.assertEqual(ctx.exception.fields, fields)
                for field in fields:
                    self.assertIn(field, str(ctx.exception))
                self.assertNotIn('ZEBRA', str(ctx.exception))
                self.assertIsNone(ctx.exception.__context__)  # a traceback would quote the value
                messages.add(str(ctx.exception))
        self.assertEqual(len(messages), 1, messages)


class SameTablesTests(SimpleTestCase):
    def test_the_edge_copy_is_the_same_file(self):
        hosted_file, edge_file = (Path(m.__file__).read_text('utf-8') for m in (hosted_readings, edge_readings))
        self.assertEqual(hosted_file, edge_file, 'Copy deployments/readings.py to multition_edge/readings.py.')
        self.assertNotIn('django', hosted_file.lower().replace('without django', ''))

    def test_tables_are_equal_and_cover_every_modality(self):
        def plain(module):
            return {
                modality: {name: (type(rule).__name__, vars(rule)) for name, rule in table.items()}
                for modality, table in module.READINGS.items()
            }

        self.assertEqual(plain(hosted_readings), plain(edge_readings))
        self.assertEqual(set(hosted_readings.READINGS), set(COMPLETE))

    def test_reference_values_are_inside_the_limits(self):
        for modality in COMPLETE:
            for name, rule in numbers(modality).items():
                if rule.reference is not None:
                    self.assertTrue(rule.low <= rule.reference <= rule.high, name)


class UnreadableValueTests(EngineReadingsTestCase):
    def test_a_value_that_is_not_a_finite_number_is_refused(self):
        for modality, complete in COMPLETE.items():
            for name in numbers(modality):
                for bad in NOT_NUMBERS:
                    self.assertRefused(modality, {**complete, name: bad}, name)

    def test_a_value_outside_what_can_be_measured_is_refused(self):
        for modality, complete in COMPLETE.items():
            for name, rule in numbers(modality).items():
                for bad in (rule.low - 0.01, rule.high + 0.01, -1e9, 1e9):
                    self.assertRefused(modality, {**complete, name: bad}, name)

    def test_the_limits_themselves_are_accepted(self):
        for modality, complete in COMPLETE.items():
            for name, rule in numbers(modality).items():
                for edge_value in (rule.low, rule.high):
                    for run, _ in self.on_both():
                        run(modality, {**complete, name: edge_value})

    def test_every_bad_reading_is_named_at_once(self):
        self.assertRefused(
            'ecg_biosignal',
            {'heart_rate_bpm': 'ZEBRA', 'rr_intervals_ms': [800, 'ZEBRA', 810], 'qtc_ms': 0},
            'heart_rate_bpm', 'rr_intervals_ms', 'qtc_ms',
        )  # fmt: skip

    def test_numeric_text_still_works(self):
        for modality, name in FIRST_READING.items():
            value = COMPLETE[modality][name]
            for run, _ in self.on_both():
                as_text = run(modality, {**COMPLETE[modality], name: f' {value} '})
                self.assertEqual(as_text['clinical_report'], run(modality, COMPLETE[modality])['clinical_report'])

    def test_zero_counts_where_it_is_possible_and_is_refused_where_it_is_not(self):
        for modality, complete in COMPLETE.items():
            for name in numbers(modality):
                if name not in ZERO_IS_POSSIBLE:
                    for zero in (0, 0.0, '0'):
                        self.assertRefused(modality, {**complete, name: zero}, name)
                    continue
                for run, _ in self.on_both():
                    metrics = run(modality, {**complete, name: 0})['clinical_report']['metrics']
                    if name in metrics:
                        self.assertEqual(metrics[name], 0, name)

    def test_zero_is_scored_as_zero(self):
        for run, _ in self.on_both():
            self.assertGreater(
                run('clinical_lab_panel', {**COMPLETE['clinical_lab_panel'], 'egfr_ml_min': 0})['risk_score'],
                run('clinical_lab_panel', {**COMPLETE['clinical_lab_panel'], 'egfr_ml_min': 92})['risk_score'],
            )
            poor = run('chest_xray_dicom', {'cardiothoracic_ratio': 0.45, 'image_quality_snr_db': 0})
            fine = run('chest_xray_dicom', {'cardiothoracic_ratio': 0.45, 'image_quality_snr_db': 26})
            self.assertLess(poor['confidence_score'], fine['confidence_score'])


class UnreadableListTests(EngineReadingsTestCase):
    LISTS = (
        ('ecg_biosignal', 'rr_intervals_ms', [800, 810, 790]),
        ('glycemic_metabolic', 'glucose_readings', [5.1, 6.2, 7.3]),
        ('glycemic_metabolic', 'glucose_readings_24h', [5.1, 6.2, 7.3]),
    )

    def test_one_bad_item_refuses_the_whole_list(self):
        for modality, name, good in self.LISTS:
            for bad in (*NOT_NUMBERS, None, 0, -5, 1e9):
                payload = {FIRST_READING[modality]: COMPLETE[modality][FIRST_READING[modality]], name: [*good, bad]}
                self.assertRefused(modality, payload, name)
        with self.assertRaisesMessage(hosted_readings.ReadingsRefused, 'glucose_readings item 2'):
            hosted('glycemic_metabolic', {'glucose_readings': [5, 'x', 6]})

    def test_something_that_is_not_a_list_is_refused(self):
        for modality, name, _good in self.LISTS:
            for bad in (800, '800', '[800, 810, 790]', {'0': 800}, True, 0, '', False):
                self.assertRefused(modality, {**COMPLETE[modality], name: bad}, name)

    def test_numeric_text_in_a_list_counts(self):
        for modality, name, good in self.LISTS:
            for run, _ in self.on_both():
                self.assertEqual(
                    run(modality, {name: [str(item) for item in good]})['clinical_report'],
                    run(modality, {name: good})['clinical_report'],
                )

    def test_too_few_intervals_to_judge_the_rhythm_are_refused(self):
        for few in ([800], [800, 1200]):
            self.assertRefused('ecg_biosignal', {'heart_rate_bpm': 72, 'rr_intervals_ms': few}, 'rr_intervals_ms')

    def test_an_empty_list_or_null_is_the_same_as_not_sent(self):
        for run, _ in self.on_both():
            for nothing in ([], None):
                report = run('ecg_biosignal', {'heart_rate_bpm': 72, 'rr_intervals_ms': nothing, 'qtc_ms': None})
                report = report['clinical_report']
                self.assertIn('rr_intervals_ms', report['readings_not_given'])
                self.assertIn('qtc_ms', report['readings_not_given'])


class FlagAndTextTests(EngineReadingsTestCase):
    def flagged(self, run, value):
        factors = run('ecg_biosignal', {'heart_rate_bpm': 72, 'irregular_rhythm': value})
        return any('Irregularity' in f['factor'] for f in factors['clinical_report']['risk_factors'])

    def test_flags_mean_what_they_say(self):
        for run, _ in self.on_both():
            for value in (True, 1, 'true', 'True', ' TRUE '):
                self.assertTrue(self.flagged(run, value), value)
            for value in (False, 0, 'false', 'False'):
                self.assertFalse(self.flagged(run, value), value)

    def test_an_unclear_flag_is_refused(self):
        for bad in ('ZEBRA', 'no', '', 2, 0.5, float('nan'), [], [False], {}):
            self.assertRefused('ecg_biosignal', {'heart_rate_bpm': 72, 'irregular_rhythm': bad}, 'irregular_rhythm')

    def test_a_flag_without_intervals_shows_no_variability_as_measured(self):
        for run, _ in self.on_both():
            report = run('ecg_biosignal', {'heart_rate_bpm': 72, 'irregular_rhythm': True})['clinical_report']
            factor = next(f for f in report['risk_factors'] if 'Irregularity' in f['factor'])
            self.assertEqual(factor['measured'], 'Flagged irregular')
            self.assertIsNone(report['metrics']['rr_variability_cv_pct'])

    def test_a_rate_alone_is_not_called_a_normal_rhythm(self):
        for run, _ in self.on_both():
            for payload in ({'heart_rate_bpm': 80}, {'heart_rate_bpm': 130}, {'heart_rate_bpm': 40}, {'heart_rate_bpm': 80, 'st_deviation_mm': 2}):
                self.assertNotIn('Sinus', everything_said(run('ecg_biosignal', payload)))
            for rhythm in ({'irregular_rhythm': False}, {'rr_intervals_ms': [750, 750, 750]}):
                self.assertIn('Normal Sinus', json.dumps(run('ecg_biosignal', {'heart_rate_bpm': 80, **rhythm})['clinical_report']))

    def test_scan_type(self):
        for bad in (7, True, ['ZEBRA'], {}):
            self.assertRefused('chest_xray_dicom', {'cardiothoracic_ratio': 0.4, 'scan_type': bad}, 'scan_type')
        for run, _ in self.on_both():
            for nothing in ({}, {'scan_type': None}, {'scan_type': ' '}):
                report = run('chest_xray_dicom', {'cardiothoracic_ratio': 0.4, **nothing})['clinical_report']
                self.assertIsNone(report['metrics']['scan_type'])
                self.assertIn('Scan (type not given)', report['summary'])
                self.assertNotIn('Chest X-Ray', json.dumps(report))


class NotGivenTests(EngineReadingsTestCase):
    def test_without_a_main_reading_the_request_is_refused(self):
        main = {
            'ecg_biosignal': ('heart_rate_bpm', 'rr_intervals_ms'),
            'glycemic_metabolic': (
                'fasting_glucose_mmol', 'fasting_glucose_mgdl', 'hba1c_pct', 'glucose_readings_24h', 'glucose_readings',
            ),
            'chest_xray_dicom': (
                'cardiothoracic_ratio', 'pulmonary_opacity_score', 'pleural_effusion_score', 'pneumothorax_score',
            ),
            'clinical_lab_panel': ('egfr_ml_min', 'crp_mg_l', 'spo2_pct', 'systolic_bp_mmhg'),
        }  # fmt: skip
        main['multimodal_risk'] = main['clinical_lab_panel']
        for modality, names in main.items():
            others = {name: value for name, value in COMPLETE[modality].items() if name not in names}
            for payload in ({}, {'note': 'ZEBRA', 'heart_rate': 190}, others, dict.fromkeys(names)):
                self.assertRefused(modality, payload, *names)
            for name in names:
                value = 126 if name == 'fasting_glucose_mgdl' else COMPLETE[modality].get(name, [5.1, 6.2])
                for run, _ in self.on_both():
                    run(modality, {name: value})

    def test_a_complete_request_mentions_nothing_missing(self):
        for modality, payload in COMPLETE.items():
            for run, _ in self.on_both():
                result = run(modality, payload)
                self.assertNotIn('readings_not_given', result['clinical_report'])
                self.assertNotIn('ot given', everything_said(result))
                self.assertEqual(len(result['fhir_diagnostic_report']['extension']), 1)

    def test_each_reading_left_out_is_named_and_not_shown_as_measured(self):
        for modality, complete in COMPLETE.items():
            for name in numbers(modality):
                if name not in complete or name == 'heart_rate_bpm':  # the rate is worked out from the intervals
                    continue
                payload = {key: value for key, value in complete.items() if key != name}
                for run, _ in self.on_both():
                    result = run(modality, payload)
                    report, fhir = result['clinical_report'], result['fhir_diagnostic_report']
                    self.assertEqual(report['readings_not_given'], [name])
                    self.assertIn(f'Not given, so a reference value was used: {name}.', report['summary'])
                    self.assertEqual(fhir['conclusion'], report['summary'])
                    self.assertEqual(fhir['extension'][1]['valueString'], name)
                    shown = {'fasting_glucose_mmol': 'fasting_glucose_mmol_l'}.get(name, name)
                    self.assertIsNone(report['metrics'].get(shown), name)

    def test_only_one_reading_sent_shows_only_that_reading(self):
        cases = {
            'ecg_biosignal': ({'heart_rate_bpm': 80}, {'heart_rate_bpm'}, {'80'}),
            'chest_xray_dicom': ({'pneumothorax_score': 0.1}, {'pneumothorax_score'}, set()),
            'clinical_lab_panel': ({'crp_mg_l': 3}, {'crp_mg_l'}, set()),
            'glycemic_metabolic': ({'fasting_glucose_mmol': 5.0}, {'fasting_glucose_mmol_l', 'readings_analyzed'}, {'5.0'}),
        }
        for modality, (payload, shown, digits) in cases.items():
            for run, _ in self.on_both():
                report = run(modality, payload)['clinical_report']
                self.assertLessEqual({k for k, v in report['metrics'].items() if v is not None}, shown)
                for factor in report['risk_factors']:
                    if not any(digit in factor['measured'] for digit in digits):
                        self.assertIn('ot given', factor['measured'], factor)

    def test_picture_quality_is_not_passed_when_it_was_not_given(self):
        report = hosted('chest_xray_dicom', {'cardiothoracic_ratio': 0.4})['clinical_report']
        self.assertIsNone(report['metrics']['quality_gate_passed'])
        self.assertNotIn('PASS', report['summary'])

    def test_a_reference_hba1c_is_not_reported_as_a_finding(self):
        report = hosted('glycemic_metabolic', {'fasting_glucose_mmol': 5.0})['clinical_report']
        self.assertNotIn('Borderline', json.dumps(report['risk_factors']))
        self.assertEqual(report['risk_factors'][0]['factor'], 'HbA1c Not Given')

    def test_only_given_readings_are_quoted_in_a_shared_factor(self):
        for run, _ in self.on_both():
            report = run('glycemic_metabolic', {'hba1c_pct': 5.0, 'systolic_bp_mmhg': 150})['clinical_report']
            load = next(f for f in report['risk_factors'] if 'Cardiometabolic' in f['factor'])
            self.assertIn('150', load['measured'])
            self.assertNotIn('74', load['measured'])

    def test_without_a_series_no_time_in_range_is_claimed(self):
        for run, _ in self.on_both():
            for payload in ({'hba1c_pct': 9.8}, {'fasting_glucose_mmol': 3.8}, {'fasting_glucose_mmol': 5, 'hba1c_pct': 5}):
                report = run('glycemic_metabolic', payload)['clinical_report']
                self.assertNotIn('TIR', json.dumps(report))
                self.assertNotIn('TBR', json.dumps(report))
                self.assertIn('no glucose series given', report['summary'])
                for name in ('time_in_range_pct', 'time_below_range_pct', 'mean_glucose_mmol_l', 'glycemic_variability_cv_pct'):
                    self.assertIsNone(report['metrics'][name], name)

    def test_the_stored_report_keeps_the_names(self):
        result = hosted('ecg_biosignal', {'heart_rate_bpm': 137.4})
        report, fhir = strip_echoed_inputs(
            result['clinical_report'], result['fhir_diagnostic_report'], risk_tier='low', risk_score=0.1
        )
        self.assertEqual(report['readings_not_given'], result['clinical_report']['readings_not_given'])
        self.assertIn('Not given, so a reference value was used: rr_intervals_ms', report['summary'])
        self.assertEqual(fhir['conclusion'], report['summary'])
        self.assertIn('pr_interval_ms', label_demonstration_fhir(fhir, 'Package')['extension'][1]['valueString'])
        self.assertNotIn('137', json.dumps([report, fhir]))


class HeartRateFromIntervalsTests(EngineReadingsTestCase):
    def test_a_missing_rate_is_worked_out_from_the_intervals(self):
        for run, _ in self.on_both():
            report = run('ecg_biosignal', {'rr_intervals_ms': [400, 400, 400]})['clinical_report']
            self.assertEqual(report['metrics']['heart_rate_bpm'], 150.0)
            self.assertIn('Tachycardia', [f['factor'] for f in report['risk_factors']])
            self.assertIn('heart_rate_bpm was worked out from rr_intervals_ms', report['summary'])
            self.assertNotIn('heart_rate_bpm', report['readings_not_given'])

    def test_a_measured_rate_of_72_is_kept(self):
        for run, _ in self.on_both():
            report = run('ecg_biosignal', {'heart_rate_bpm': 72, 'rr_intervals_ms': [400, 400, 400]})['clinical_report']
            self.assertEqual(report['metrics']['heart_rate_bpm'], 72)


class GlucoseUnitTests(EngineReadingsTestCase):
    def test_fasting_glucose_in_mg_dl_is_used(self):
        for run, _ in self.on_both():
            low = {'fasting_glucose_mgdl': 45}
            for payload in (low, {'unit': 'mg/dL', 'fasting_glucose_mmol': 45}):
                factors = run('glycemic_metabolic', payload)['clinical_report']['risk_factors']
                self.assertTrue(any('Hypoglycemia' in f['factor'] for f in factors), payload)
                self.assertTrue(any(f['measured'] == 'Fasting 2.5 mmol/L' for f in factors), payload)
        self.assertRefused('glycemic_metabolic', {'fasting_glucose_mgdl': 'ZEBRA'}, 'fasting_glucose_mgdl')
        self.assertRefused('glycemic_metabolic', {'unit': 'mg/dL', 'fasting_glucose_mmol': 5000}, 'fasting_glucose_mmol')

    def test_series_items_over_35_are_read_as_mg_dl(self):
        """Documented behaviour, kept as it was."""
        for run, _ in self.on_both():
            metrics = run('glycemic_metabolic', {'glucose_readings': [90.091, 180.182]})['clinical_report']['metrics']
            self.assertEqual(metrics['mean_glucose_mmol_l'], 7.5)


class SameAnswerTests(EngineReadingsTestCase):
    def test_scores_of_complete_requests_did_not_change(self):
        expected = {
            'ecg_biosignal': (0.98, 0.98),
            'glycemic_metabolic': (0.98, 0.96),
            'chest_xray_dicom': (0.99, 0.79),
            'clinical_lab_panel': (0.98, 0.68),
        }
        for modality, scores in expected.items():
            self.assertEqual(tuple(run(modality, COMPLETE[modality])['risk_score'] for run in (hosted, edge)), scores)

    def test_both_name_the_same_readings_and_show_the_same_metrics(self):
        for modality, complete in COMPLETE.items():
            for name, value in complete.items():
                for payload in ({name: value}, {k: v for k, v in complete.items() if k != name}):
                    with self.subTest(modality=modality, payload=payload):
                        refused = ()
                        try:
                            ours = hosted(modality, payload)['clinical_report']
                        except hosted_readings.ReadingsRefused as exc:
                            refused = exc.fields
                        if refused:
                            self.assertRefused(modality, payload, *refused)
                            continue
                        theirs = edge(modality, payload)['clinical_report']
                        self.assertEqual(ours.get('readings_not_given'), theirs.get('readings_not_given'))
                        for metric in ours['metrics'].keys() & theirs['metrics'].keys():
                            mine, other = ours['metrics'][metric], theirs['metrics'][metric]
                            if isinstance(mine, float) and other is not None:
                                self.assertAlmostEqual(mine, other, 1, metric)
                            else:
                                self.assertEqual(mine, other, metric)
