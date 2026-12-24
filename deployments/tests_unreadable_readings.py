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
from multition.testing import EdgeAnalysisOn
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


@override_settings(CLINICAL_ANALYSIS_ENABLED=True)
class EngineReadingsTestCase(EdgeAnalysisOn, SimpleTestCase):
    def on_both(self):
        return list(ENGINES.values())

    def assertNotStored(self, value, report, fhir):
        """The value is nowhere in a stored report. Its id and time are left out, because they hold chance digits."""
        kept = {name: part for name, part in fhir.items() if name not in {'id', 'issued'}}
        self.assertNotIn(value, json.dumps([report, kept]))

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
                payload['unit'] = 'mmol/L'
                self.assertRefused(modality, payload, name)
        with self.assertRaisesMessage(hosted_readings.ReadingsRefused, 'glucose_readings item 2'):
            hosted('glycemic_metabolic', {'unit': 'mmol/L', 'glucose_readings': [5, 'x', 6]})

    def test_something_that_is_not_a_list_is_refused(self):
        for modality, name, _good in self.LISTS:
            for bad in (800, '800', '[800, 810, 790]', {'0': 800}, True, 0, '', False):
                self.assertRefused(modality, {**COMPLETE[modality], name: bad}, name)

    def test_numeric_text_in_a_list_counts(self):
        for modality, name, good in self.LISTS:
            for run, _ in self.on_both():
                self.assertEqual(
                    run(modality, {'unit': 'mmol/L', name: [str(item) for item in good]})['clinical_report'],
                    run(modality, {'unit': 'mmol/L', name: good})['clinical_report'],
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
                calm = json.dumps(run('ecg_biosignal', {'heart_rate_bpm': 80, **rhythm})['clinical_report'])
                self.assertNotIn('Sinus', calm)  # the rules cannot tell where the beat starts
                self.assertNotIn('rhythm not given', calm)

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
                    run(modality, {'unit': 'mmol/L', name: value})

    def test_a_complete_request_mentions_nothing_missing(self):
        for modality, payload in COMPLETE.items():
            for run, _ in self.on_both():
                result = run(modality, payload)
                self.assertNotIn('readings_not_given', result['clinical_report'])
                self.assertNotIn('ot given', everything_said(result))
                self.assertNotIn('readings-not-given', everything_said(result))
                self.assertNotIn('unknown_fields_count', result['clinical_report'])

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
        self.assertNotStored('137', report, fhir)


def trained_edge(modality: str, payload: dict) -> dict:
    """The edge as it answers with a paid licence for the bundled model weights."""
    artifacts = Path(hosted_readings.__file__).resolve().parent.parent / 'ml_pipelines' / 'artifacts'
    runtime = LocalModelRuntime(artifacts)
    with mock.patch.object(runtime, '_bundle_is_validated', return_value=True):
        result = runtime.run_inference(package_code=EDGE_PACKAGES[modality], payload=payload)
    assert result['inference_engine'] == 'trained_ml_artifact', result['inference_engine']
    return result


class NotScoredTests(EngineReadingsTestCase):
    """A reading that was sent but does not count in the score is named, so nobody relies on it."""

    LISTS = {
        'rr_intervals_ms': ([800, 800, 800], [400, 1200, 600]),
        'glucose_readings_24h': ([5, 6, 7], [2, 15, 3], [5, 5, 5, 5, 5, 5]),
    }

    def probes(self, name, rule):
        if name in self.LISTS:
            return self.LISTS[name]
        if name == 'irregular_rhythm':
            return True, False
        return [rule.low + (rule.high - rule.low) * step / 80 for step in range(81)]

    def test_the_names_are_exactly_the_readings_that_never_move_the_answer(self):
        engines = [(hosted, set(COMPLETE)), (edge, set(COMPLETE)), (trained_edge, {'ecg_biosignal', 'glycemic_metabolic'})]
        for run, modalities in engines:
            for modality in modalities:
                table = {n: r for n, r in hosted_readings.READINGS[modality].items() if not r.other_form_of}
                calm = {name: rule.reference for name, rule in table.items() if rule.reference is not None}
                calm['unit'] = 'mmol/L'
                with_lists = {**calm, **{name: self.LISTS[name][0] for name in table if name in self.LISTS}}
                for base in (calm, with_lists):
                    for name, rule in table.items():
                        answers = {True: set(), False: set()}  # by whether the reading was listed as not scored
                        for value in self.probes(name, rule):
                            result = run(modality, {**base, name: value})
                            listed = name in result['clinical_report'].get('readings_not_scored', [])
                            answers[listed].add((result['risk_score'], result['confidence_score']))
                        with self.subTest(engine=run.__name__, modality=modality, name=name, lists=base is with_lists):
                            self.assertLessEqual(len(answers[True]), 1)
                            if answers[False]:
                                self.assertGreater(len(answers[True] | answers[False]), 1)

    def test_the_edge_names_what_only_the_hosted_rules_score(self):
        for modality, names in {
            'ecg_biosignal': ['pr_interval_ms'],
            'glycemic_metabolic': ['fasting_glucose_mmol', 'bmi'],
            'chest_xray_dicom': ['suspicious_nodule_mm'],
            'clinical_lab_panel': ['ldl_mmol_l', 'hba1c_pct'],
        }.items():
            # Small enough for the interim limit on nodules, beyond which the edge counts them too.
            result = edge(modality, {**COMPLETE[modality], **({'suspicious_nodule_mm': 7} if modality == 'chest_xray_dicom' else {})})
            report, fhir = result['clinical_report'], result['fhir_diagnostic_report']
            self.assertEqual(report['readings_not_scored'], names)
            self.assertIn(f'Sent but not used in the score: {", ".join(names)}.', report['summary'])
            self.assertEqual(fhir['conclusion'], report['summary'])
            self.assertIn(', '.join(names), [e['valueString'] for e in fhir['extension']])

    def test_only_what_was_sent_is_named(self):
        for run, _ in self.on_both():
            for modality, name in FIRST_READING.items():
                payload = {name: COMPLETE[modality][name], 'ldl_mmol_l': None, 'pr_interval_ms': None, 'bmi': None}
                if name != 'hba1c_pct':
                    self.assertNotIn('readings_not_scored', run(modality, payload)['clinical_report'])

    def test_the_second_form_of_a_reading_is_named(self):
        for run, _ in self.on_both():
            both = {'fasting_glucose_mmol': 5, 'fasting_glucose_mgdl': 400}
            self.assertEqual(run('glycemic_metabolic', both)['clinical_report']['readings_not_scored'], ['fasting_glucose_mgdl'])
            both = {'unit': 'mmol/L', 'glucose_readings': [5, 6], 'glucose_readings_24h': [15, 16]}
            self.assertEqual(run('glycemic_metabolic', both)['clinical_report']['readings_not_scored'], ['glucose_readings_24h'])
            both = {'unit': 'mmol/L', 'fasting_glucose_mgdl': 90, 'glucose_readings': [5, 6]}
            self.assertEqual(run('glycemic_metabolic', both)['clinical_report']['readings_not_scored'], ['fasting_glucose_mgdl'])

    def test_a_reading_of_another_modality_is_named(self):
        for run, _ in self.on_both():
            report = run('clinical_lab_panel', {'spo2_pct': 98, 'heart_rate_bpm': 190, 'st_deviation_mm': 'ZEBRA'})
            self.assertEqual(report['clinical_report']['readings_not_scored'], ['heart_rate_bpm', 'st_deviation_mm'])
            self.assertNotIn('ZEBRA', everything_said(report))

    def test_unknown_names_are_counted_and_never_repeated(self):
        known = {'heart_rate_bpm': 80, 'unit': 'x', 'scan_type': 'x', 'modality': 'CR', 'ZEBRA-EMPTY': None}
        for run, _ in self.on_both():
            self.assertNotIn('unknown_fields_count', run('ecg_biosignal', known)['clinical_report'])
            one = run('ecg_biosignal', {**known, 'ZEBRA hart_rate': 190})
            self.assertEqual(one['clinical_report']['unknown_fields_count'], 1)
            self.assertIn('1 field with an unknown name was ignored.', one['clinical_report']['summary'])
            two = run('ecg_biosignal', {**known, 'ZEBRA hart_rate': 190, 'ZEBRA': 'ZEBRA'})
            self.assertEqual(two['clinical_report']['unknown_fields_count'], 2)
            self.assertIn('2 fields with unknown names were ignored.', two['clinical_report']['summary'])
            self.assertIn(2, [e.get('valueInteger') for e in two['fhir_diagnostic_report']['extension']])
            self.assertNotIn('ZEBRA', everything_said(one) + everything_said(two))

    def test_the_stored_report_keeps_the_notes(self):
        result = hosted('ecg_biosignal', {**COMPLETE['ecg_biosignal'], 'bmi': 31.7, 'ZEBRA': 1})
        report, fhir = strip_echoed_inputs(
            result['clinical_report'], result['fhir_diagnostic_report'], risk_tier='low', risk_score=0.1
        )
        self.assertEqual((report['readings_not_scored'], report['unknown_fields_count']), (['bmi'], 1))
        self.assertIn('Sent but not used in the score: bmi. 1 field with', report['summary'])
        self.assertEqual(fhir['conclusion'], report['summary'])
        self.assertEqual(label_demonstration_fhir(fhir, 'P')['extension'], result['fhir_diagnostic_report']['extension'])
        self.assertNotStored('31.7', report, fhir)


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
    """The unit of a glucose value is never guessed from its size."""

    SERIES = ('glucose_readings', 'glucose_readings_24h')

    def mean(self, run, payload):
        return run('glycemic_metabolic', payload)['clinical_report']['metrics']['mean_glucose_mmol_l']

    def test_known_spellings_of_the_unit(self):
        for run, _ in self.on_both():
            for name in self.SERIES:
                for unit in ('mg/dL', 'MG/DL', ' mg / dl ', 'mgdl'):
                    self.assertEqual(self.mean(run, {'unit': unit, name: [180.182, 90.091]}), 7.5, unit)
                for unit in ('mmol/L', 'MMOL/L', ' mmol / l ', 'mmol'):
                    self.assertEqual(self.mean(run, {'unit': unit, name: [7, 8]}), 7.5, unit)

    def test_any_other_unit_is_refused(self):
        for bad in ('ZEBRA', '', ' ', 'mg', 'g/L', 'mg/L', 'mmol/mol', 5, True, False, ['mg/dL'], {}, float('nan')):
            for reading in ({'glucose_readings': [5, 6]}, {'fasting_glucose_mmol': 5}, {'hba1c_pct': 6}):
                self.assertRefused('glycemic_metabolic', {'unit': bad, **reading}, 'unit')

    def test_a_low_series_in_mg_dl_is_a_severe_low(self):
        for run, _ in self.on_both():
            for name in self.SERIES:
                result = run('glycemic_metabolic', {'unit': 'mg/dL', name: [32, 30, 35]})
                self.assertEqual(result['clinical_report']['metrics']['mean_glucose_mmol_l'], 1.79)
                self.assertTrue(
                    any('min 1.7 mmol/L' in f['measured'] for f in result['clinical_report']['risk_factors'])
                )

    def test_high_items_in_mmol_l_are_kept_up_to_35_and_refused_above(self):
        for run, _ in self.on_both():
            self.assertEqual(self.mean(run, {'unit': 'mmol/L', 'glucose_readings': [32, 35]}), 33.5)
        for name in self.SERIES:
            self.assertRefused('glycemic_metabolic', {'unit': 'mmol/L', name: [6, 35.1]}, name)
            self.assertRefused('glycemic_metabolic', {'unit': 'mmol/L', name: [126, 140]}, name)

    def test_a_series_without_a_unit_is_always_refused(self):
        for series in ([5, 10, 19.9], [90, 180], [15], [40], [32, 30], [5, 6, 90], ['7.1']):
            for name in self.SERIES:
                for unit in ({}, {'unit': None}):
                    self.assertRefused('glycemic_metabolic', {'hba1c_pct': 6, name: series, **unit}, 'unit')
        self.assertRefused('glycemic_metabolic', {'glucose_readings': [5], 'glucose_readings_24h': [90]}, 'unit')
        for name in self.SERIES:  # the unit is asked for in the same answer as the bad item
            self.assertRefused('glycemic_metabolic', {name: [5, 'ZEBRA']}, name, 'unit')
        with self.assertRaisesMessage(hosted_readings.ReadingsRefused, 'Send unit as mg/dL or mmol/L'):
            hosted('glycemic_metabolic', {'glucose_readings': [5, 6]})

    def test_a_series_that_was_not_sent_needs_no_unit(self):
        for run, _ in self.on_both():
            for nothing in ([], None):
                run('glycemic_metabolic', {'hba1c_pct': 6, 'glucose_readings': nothing, 'glucose_readings_24h': nothing})

    def test_a_fasting_value_above_35_needs_a_unit(self):
        for value in (35.1, 40, 126, 180, '250', 2700):
            self.assertRefused('glycemic_metabolic', {'fasting_glucose_mmol': value}, 'unit')
        with self.assertRaisesMessage(hosted_readings.ReadingsRefused, 'or use fasting_glucose_mgdl'):
            hosted('glycemic_metabolic', {'fasting_glucose_mmol': 180})
        self.assertRefused('glycemic_metabolic', {'fasting_glucose_mmol': 2701}, 'fasting_glucose_mmol')
        for payload, mmol in (
            ({'fasting_glucose_mmol': 35}, 35),
            ({'fasting_glucose_mmol': 40, 'unit': 'mmol/L'}, 40),
            ({'fasting_glucose_mgdl': 400}, 22.2),
        ):
            self.assertAlmostEqual(
                hosted('glycemic_metabolic', payload)['clinical_report']['metrics']['fasting_glucose_mmol_l'], mmol, 1
            )
            self.assertIn(f'Fasting {mmol:.1f} mmol/L', json.dumps(edge('glycemic_metabolic', payload)['clinical_report']))
        self.assertRefused('glycemic_metabolic', {'fasting_glucose_mmol': 151, 'unit': 'mmol/L'}, 'fasting_glucose_mmol')

    def test_fasting_glucose_in_mg_dl(self):
        for run, _ in self.on_both():
            for payload in (
                {'fasting_glucose_mgdl': 45},
                {'fasting_glucose_mgdl': 45, 'unit': 'mmol/L'},
                {'fasting_glucose_mmol': 45, 'unit': 'mg/dL'},
            ):
                factors = run('glycemic_metabolic', payload)['clinical_report']['risk_factors']
                self.assertTrue(any(f['measured'] == 'Fasting 2.5 mmol/L' for f in factors), payload)
            low = run('glycemic_metabolic', {'fasting_glucose_mgdl': 25, 'unit': 'mg/dL'})['clinical_report']
            self.assertIn('Fasting 1.4 mmol/L', json.dumps(low))
        self.assertRefused('glycemic_metabolic', {'fasting_glucose_mgdl': 'ZEBRA'}, 'fasting_glucose_mgdl')
        self.assertRefused('glycemic_metabolic', {'unit': 'mg/dL', 'fasting_glucose_mmol': 5000}, 'fasting_glucose_mmol')

    def test_a_small_fasting_value_in_mg_dl_contradicts_the_name_of_the_field(self):
        for value in (30, 25, 5.4, '7'):
            self.assertRefused('glycemic_metabolic', {'unit': 'mg/dL', 'fasting_glucose_mmol': value}, 'fasting_glucose_mmol')
        with self.assertRaisesMessage(hosted_readings.ReadingsRefused, 'use fasting_glucose_mgdl'):
            hosted('glycemic_metabolic', {'unit': 'mg/dL', 'fasting_glucose_mmol': 25})

    def test_the_unit_of_another_modality_is_not_read(self):
        for run, _ in self.on_both():
            run('clinical_lab_panel', {'spo2_pct': 98, 'unit': 'ZEBRA'})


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


class HostedApiTests(PayloadPrivacyTestCase):
    def setUp(self):
        super().setUp()
        self.deployment.monthly_call_quota = 1
        self.deployment.save()
        make_sellable(self, self.packages['ecg_biosignal'], self.admin)
        _key, self.live_key = DeploymentApiKey.issue_key(
            deployment=self.deployment, name='Live', environment='live', rate_limit_per_minute=1000
        )

    def post_text(self, text):
        return self.api.post(
            '/api/v1/deployments/inference/', text, content_type='application/json', HTTP_X_MULTITION_KEY=self.live_key
        )

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_refused_before_it_is_counted_or_stored(self):
        self.opt_in()
        payload = {'heart_rate_bpm': 'ZEBRA-7731', 'qtc_ms': 98765.4}
        for run_async in (False, True):
            body = {'package_code': self.packages['ecg_biosignal'].code, 'payload': payload, 'async': run_async}
            with (
                self.subTest(run_async=run_async),
                self.assertNoLogs('deployments', 'DEBUG'),
                mock.patch('deployments.api_views.reserve_monthly_quota') as reserve,
            ):
                response = self.post_text(json.dumps(body))
                reserve.assert_not_called()
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()['fields'], ['heart_rate_bpm', 'qtc_ms'])
            self.assertIn('heart_rate_bpm must be a number', response.json()['detail'])
            self.assertNotIn('ZEBRA', response.content.decode())
            self.assertNotIn('98765', response.content.decode())
        self.assertFalse(InferenceJob.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action='clinical_inference_executed').exists())
        self.assertEqual(self.deployment.current_month_usage(), 0)
        self.assertNotStored(['ZEBRA-7731', '98765'])
        cache.clear()
        body['payload'] = {'heart_rate_bpm': 80}
        self.assertEqual(self.post_text(json.dumps(body)).status_code, 201)

    def test_every_modality_refuses_through_the_api(self):
        for modality, name in FIRST_READING.items():
            for run_async in (False, True):
                response = self.submit(modality, {**COMPLETE[modality], name: 0}, **{'async': run_async})
                self.assertEqual((response.status_code, response.json()['fields']), (400, [name]))
                response = self.submit(modality, {}, **{'async': run_async})
                self.assertEqual(response.status_code, 400)
                self.assertIn(name, response.json()['fields'])
        self.assertFalse(InferenceJob.objects.exists())

    def test_nan_and_infinity_in_the_body_are_refused(self):
        code = self.packages['ecg_biosignal'].code
        for word in ('NaN', 'Infinity', '-Infinity', '1e999'):
            for name in ('heart_rate_bpm', 'rr_intervals_ms'):
                value = word if name == 'heart_rate_bpm' else f'[800, 810, {word}]'
                response = self.post_text(f'{{"package_code": "{code}", "payload": {{"{name}": {value}}}}}')
                self.assertEqual(response.status_code, 400, word)
        self.assertFalse(InferenceJob.objects.exists())

    def test_the_stored_report_and_webhook_summary_name_what_was_not_given(self):
        job_id = self.submit('ecg_biosignal', {'heart_rate_bpm': 137.4}).json()['job_id']
        saved = self.api.get(f'/api/v1/deployments/inference/{job_id}/').json()
        self.assertIn('qtc_ms', saved['clinical_report']['readings_not_given'])
        self.assertIn('qtc_ms', InferenceJob.objects.get().labelled_report['summary'])
        self.assertIn('qtc_ms', saved['fhir_diagnostic_report']['extension'][1]['valueString'])

    def test_a_job_that_skips_the_api_fails_and_keeps_no_reading(self):
        self.opt_in()
        for start in (execute_inference_job, queue_inference_job):
            with (
                self.subTest(start=start.__name__),
                self.assertLogs('deployments.tasks', 'WARNING') as logs,
                mock.patch('deployments.tasks.run_inference_job_task.delay') as delay,
            ):
                job = self.new_job()
                start(job, {'heart_rate_bpm': 'ZEBRA-7731'})
                delay.assert_not_called()
            job.refresh_from_db()
            self.assertEqual((job.status, job.billable_units), ('failed', 0))
            self.assertIn('heart_rate_bpm', job.error_message)
            self.assertIsNone(job.retained_input)
            self.assertIn('heart_rate_bpm', '\n'.join(logs.output))
            self.assertNotIn('ZEBRA', '\n'.join(logs.output))
        self.assertNotStored(['ZEBRA-7731'])

    def test_the_sandbox_explains_the_refusal(self):
        self.client.force_login(self.admin)

        def run(text):
            package, client = self.packages['ecg_biosignal'].pk, self.deployment.pk
            form = {'package_id': package, 'client_id': client, 'payload_json': text}
            return self.client.post(reverse('deployments:sandbox'), form)

        response = run('{"heart_rate_bpm": "ZEBRA-7731"}')
        self.assertContains(response, 'heart_rate_bpm must be a number from 10 to 400', status_code=400)
        self.assertContains(run('{}'), 'Send at least one of: heart_rate_bpm, rr_intervals_ms', status_code=400)
        self.assertContains(run('{"heart_rate_bpm": NaN}'), 'must be a valid JSON object')
        self.assertContains(run('{"heart_rate_bpm": 80, "note": Infinity}'), 'must be a valid JSON object')
        self.assertFalse(InferenceJob.objects.exists())
        self.assertNotStored(['ZEBRA-7731'])
        self.assertContains(run('{"heart_rate_bpm": 80}'), 'Not given, so a reference value was used: rr_intervals_ms')


class EdgeServerTests(EdgeAnalysisOn, SimpleTestCase):
    def test_refused_with_400_and_nothing_recorded(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        telemetry = OfflineTelemetryQueue(Path(folder.name) / 'edge.sqlite3')
        license_ok = SimpleNamespace(valid=True, model_ref='')
        config = EdgeServerConfig(
            device_id='EDGE', hardware_fingerprint='HW', runtime=LocalModelRuntime(), telemetry=telemetry,
            license_guard=SimpleNamespace(authorize_package=lambda code: license_ok),
        )  # fmt: skip
        server = create_edge_server('127.0.0.1', 0, config)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_address[1]}'

        def post(payload_text):
            body = f'{{"package_code": "PKG-CARDIO-ECG-01", "payload": {payload_text}}}'.encode()
            try:
                with urllib_request.urlopen(f'{base}/v1/inference', data=body, timeout=10) as response:
                    return response.status, json.load(response)
            except urllib_error.HTTPError as exc:
                return exc.code, json.load(exc)

        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                for value in ('"ZEBRA"', '0', '1e999', 'true', '"nan"'):
                    code, answer = post(f'{{"heart_rate_bpm": {value}}}')
                    self.assertEqual((code, answer['fields']), (400, ['heart_rate_bpm']), value)
                    self.assertNotIn('ZEBRA', json.dumps(answer))
                for value in ('NaN', 'Infinity', '-Infinity'):
                    self.assertEqual(post(f'{{"heart_rate_bpm": {value}}}')[0], 400, value)
                    self.assertEqual(post(f'{{"heart_rate_bpm": 80, "note": {value}}}')[0], 400, value)
                self.assertEqual(post('{}')[0], 400)
                self.assertEqual(telemetry.total_count(), 0)

                code, answer = post('{"heart_rate_bpm": 80, "pr_interval_ms": 240, "ZEBRA": 1}')
                self.assertEqual(code, 201)
                with urllib_request.urlopen(base + answer['fhir_url'], timeout=10) as response:
                    saved = json.load(response)
        finally:
            server.shutdown()
            server.server_close()
        self.assertIn('qtc_ms', saved['extension'][1]['valueString'])
        self.assertEqual(saved['extension'][2]['valueString'], 'pr_interval_ms')
        self.assertEqual(saved['extension'][3]['valueInteger'], 1)
        self.assertNotIn('ZEBRA', json.dumps([answer, saved]) + output.getvalue())
