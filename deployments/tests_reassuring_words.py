"""
High glucose is never low risk, and no report sounds reassuring about a reading that its rules cannot judge.
Every rule is checked on the hosted engine, on the edge rules and on the edge with trained weights.
"""

from __future__ import annotations

import json
import re

import deployments.engine as hosted_engine
import deployments.readings as hosted_readings
import multition_edge.engine as edge_engine
from deployments.tests_unreadable_readings import (
    COMPLETE,
    EngineReadingsTestCase,
    edge,
    everything_said,
    hosted,
    trained_edge,
)
from multition_edge.telemetry import strip_readings

TIERS = ('low', 'moderate', 'elevated', 'high', 'critical')
ABOVE = 'Glucose Above Range (severity not scored)'
SENTENCE = 'Glucose is above range, and these rules do not score how severe it is.'
REVIEW = 'Glucose is above range: a clinician should review this person promptly.'


def answers(modality, payload):
    """(engine name, answer) for each engine that can answer this modality."""
    engines = [hosted, edge]
    if modality in {'ecg_biosignal', 'glycemic_metabolic'}:
        engines.append(trained_edge)
    return [(run.__name__, run(modality, payload)) for run in engines]


class HighGlucoseTests(EngineReadingsTestCase):
    CALM = {'hba1c_pct': 5.0, 'resting_hr_bpm': 60, 'systolic_bp_mmhg': 115, 'bmi': 22, 'unit': 'mmol/L'}

    def assertAboveRange(self, payload, measured):
        for with_others in (payload, {**self.CALM, **payload}):
            for engine, result in answers('glycemic_metabolic', with_others):
                with self.subTest(engine=engine, payload=with_others):
                    report = result['clinical_report']
                    self.assertGreaterEqual(TIERS.index(result['risk_tier']), TIERS.index('elevated'))
                    self.assertGreaterEqual(result['risk_score'], 0.42)  # the score never contradicts the tier
                    self.assertEqual(report['risk_factors'][0]['factor'], ABOVE)
                    self.assertEqual(report['risk_factors'][0]['measured'], measured)
                    self.assertEqual(report['risk_factors'][0]['detail'], SENTENCE)
                    self.assertEqual(report['recommended_clinical_actions'][0], REVIEW)
                    self.assertIn(SENTENCE, report['summary'])
                    self.assertIn(SENTENCE, result['fhir_diagnostic_report']['conclusion'])

    def assertNotAboveRange(self, payload):
        for engine, result in answers('glycemic_metabolic', payload):
            with self.subTest(engine=engine, payload=payload):
                self.assertNotIn('bove range', everything_said(result))
                self.assertNotIn('Above Range', everything_said(result))

    def test_the_case_that_was_found(self):
        series = {'unit': 'mmol/L', 'glucose_readings_24h': [30, 32, 34, 33]}
        self.assertAboveRange(series, '100.0% above 10.0 mmol/L (max 34.0 mmol/L)')
        self.assertAboveRange({'unit': 'mg/dL', 'glucose_readings': [540.546] * 3}, '100.0% above 10.0 mmol/L (max 30.0 mmol/L)')

    def test_a_fasting_value_above_10(self):
        for value in (10.1, 20, 35):
            self.assertAboveRange({'fasting_glucose_mmol': value}, f'Fasting {value:.1f} mmol/L')
        self.assertAboveRange({'fasting_glucose_mgdl': 400}, 'Fasting 22.2 mmol/L')
        for value in (4.6, 5.6, 10.0):
            self.assertNotAboveRange({'fasting_glucose_mmol': value})

    def test_a_high_fasting_value_counts_next_to_a_calm_series(self):
        payload = {'unit': 'mmol/L', 'fasting_glucose_mmol': 25, 'glucose_readings_24h': [6, 6, 6]}
        self.assertAboveRange(payload, 'Fasting 25.0 mmol/L')
        for _engine, result in answers('glycemic_metabolic', payload):
            self.assertNotIn('fasting_glucose_mmol', result['clinical_report'].get('readings_not_scored', []))

    def test_the_limits_for_a_series(self):
        def series(*high, size):
            return {'unit': 'mmol/L', 'glucose_readings_24h': [*high, *[6.0] * (size - len(high))]}

        self.assertAboveRange(series(11, size=4), '25.0% above 10.0 mmol/L (max 11.0 mmol/L)')
        self.assertNotAboveRange(series(11, size=5))
        self.assertNotAboveRange(series(*[10.0] * 5, size=5))
        self.assertNotAboveRange(series(13.8, size=20))

    def test_one_very_high_reading_among_many_is_enough(self):
        for value in (13.9, 14, 20, 33):
            for size in (20, 97, 288):
                share = 100 / size
                payload = {'unit': 'mmol/L', 'glucose_readings_24h': [*[6.0] * (size - 1), value]}
                self.assertAboveRange(payload, f'{share:.1f}% above 10.0 mmol/L (max {value:.1f} mmol/L)')
        self.assertAboveRange(
            {'unit': 'mg/dL', 'glucose_readings': [*[108] * 96, 250]}, '1.0% above 10.0 mmol/L (max 13.9 mmol/L)'
        )
        self.assertNotAboveRange({'unit': 'mg/dL', 'glucose_readings': [*[108] * 96, 249]})

    def test_low_and_high_glucose_in_one_series_are_both_reported(self):
        for _engine, result in answers('glycemic_metabolic', {'unit': 'mmol/L', 'glucose_readings_24h': [2.5, 6, 18, 19]}):
            names = [factor['factor'] for factor in result['clinical_report']['risk_factors']]
            self.assertEqual(names[0], ABOVE)
            self.assertTrue(any(name.startswith('Hypoglycemia Exposure') for name in names))

    def test_the_stored_report_still_says_it(self):
        result = hosted('glycemic_metabolic', {'fasting_glucose_mmol': 20})
        report, fhir = hosted_engine.strip_echoed_inputs(
            result['clinical_report'], result['fhir_diagnostic_report'],
            risk_tier=result['risk_tier'], risk_score=result['risk_score'],
        )  # fmt: skip
        self.assertEqual((report['risk_factors'][0]['factor'], report['risk_factors'][0]['detail']), (ABOVE, SENTENCE))
        self.assertIn('Glucose Above Range', fhir['conclusion'])
        self.assertNotIn('20.0', json.dumps([report, fhir]))

    def test_the_lowest_score_is_the_start_of_elevated_on_both_engines(self):
        lowest = hosted_readings.LIMIT_LOWEST_SCORE
        for tier in (hosted_engine._tier_from_score, edge_engine._tier):
            self.assertEqual((tier(lowest), tier(lowest - 0.0001)), ('elevated', 'moderate'))


class LimitTests(EngineReadingsTestCase):
    """Every interim limit, at and beyond it, in every engine that takes the reading."""

    CALM = {
        'ecg_biosignal': {'heart_rate_bpm': 72},
        'glycemic_metabolic': {'unit': 'mmol/L', 'hba1c_pct': 5.0},
        'chest_xray_dicom': {'cardiothoracic_ratio': 0.45},
        'clinical_lab_panel': {'spo2_pct': 98},
    }

    def cases(self):
        """(modality, limit, payload with a value) for a value inside, at, just beyond and far beyond each limit."""
        for limit in hosted_readings.LIMITS:
            for modality, calm in self.CALM.items():
                rule = hosted_readings.READINGS[modality].get(limit.reading)
                if rule is None:
                    continue
                step, end = (0.01, 35 if 'glucose' in limit.reading else rule.high)
                if limit.side == 'Below':
                    step, end = -step, rule.low
                for place, value in (
                    ('inside', limit.value - step), ('at', limit.value), ('beyond', limit.value + step), ('far', end),
                ):  # fmt: skip
                    if limit.reading in hosted_readings.GLUCOSE_SERIES:
                        value = [value] * 3 + [6.0] * (9 if limit.percent else 285)
                    yield limit, place, modality, {**calm, limit.reading: value}

    def test_each_limit_at_and_beyond_it(self):
        engines = set()
        for limit, place, modality, payload in self.cases():
            reached = place in {'beyond', 'far'} or (place == 'at' and '=' in limit.sign)
            name = f'{hosted_readings.LIMIT_LABELS[limit.reading]} {limit.side} Range (severity not scored)'
            for engine, result in answers(modality, payload):
                engines.add(engine)
                with self.subTest(engine=engine, reading=limit.reading, sign=limit.sign, place=place):
                    report = result['clinical_report']
                    names = [factor['factor'] for factor in report['risk_factors']]
                    if not reached:
                        self.assertNotIn(name, names)
                        continue
                    self.assertEqual(names[0], name)
                    self.assertGreaterEqual(TIERS.index(result['risk_tier']), TIERS.index('elevated'))
                    self.assertGreaterEqual(result['risk_score'], 0.42)
                    label = hosted_readings.LIMIT_LABELS[limit.reading]
                    sentence = f'{label} is {limit.side.lower()} range'
                    self.assertEqual(
                        report['recommended_clinical_actions'][0], f'{sentence}: a clinician should review this person promptly.'
                    )
                    self.assertIn(f'{sentence}, and these rules', result['fhir_diagnostic_report']['conclusion'])
                    self.assertNotIn(limit.reading, report.get('readings_not_scored', []))
        self.assertEqual(engines, {'hosted', 'edge', 'trained_edge'})

    def test_every_limit_has_a_label_and_a_source(self):
        for limit in hosted_readings.LIMITS:
            self.assertIn(limit.reading, hosted_readings.LIMIT_LABELS)
            self.assertRegex(limit.read, r'^20\d\d-\d\d-\d\d$')
            self.assertGreater(len(limit.source), 20)

    def test_two_readings_beyond_their_limits_are_both_named(self):
        for _engine, result in answers('clinical_lab_panel', {'spo2_pct': 80, 'systolic_bp_mmhg': 60}):
            self.assertEqual(
                result['clinical_report']['recommended_clinical_actions'][0],
                'Systolic Blood Pressure is below range and Oxygen Saturation is below range: '
                'a clinician should review this person promptly.',
            )

    def test_a_calm_rate_does_not_hide_intervals_beyond_the_limit(self):
        for interval, side in ((300, 'Above'), (2000, 'Below')):
            payload = {'heart_rate_bpm': 72, 'rr_intervals_ms': [interval] * 4}
            for _engine, result in answers('ecg_biosignal', payload):
                factor = result['clinical_report']['risk_factors'][0]
                self.assertEqual(factor['factor'], f'Heart Rate {side} Range (severity not scored)')
                self.assertEqual(factor['measured'], f'{60000 / interval:g} BPM')

    def test_a_reference_value_never_reaches_a_limit(self):
        for modality, calm in self.CALM.items():
            for _engine, result in answers(modality, calm):
                self.assertNotIn('readings_beyond_limits', result['clinical_report'])

    # The best possible values, or values that only say that the picture is good.
    HARMLESS = {
        ('spo2_pct', 'high'), ('crp_mg_l', 'low'), ('suspicious_nodule_mm', 'low'), ('image_quality_snr_db', 'high'),
        ('pulmonary_opacity_score', 'low'), ('pleural_effusion_score', 'low'), ('pneumothorax_score', 'low'),
    }

    def test_every_extreme_value_is_found_or_named_as_without_a_limit(self):
        for modality, calm in self.CALM.items():
            for name, rule in hosted_readings.READINGS[modality].items():
                if not hasattr(rule, 'low') or rule.other_form_of:
                    continue
                ends = {'low': rule.low, 'high': 35 if 'glucose' in name else rule.high}
                for side, value in ends.items():
                    if (name, side) in self.HARMLESS:
                        continue
                    payload = {**calm, name: [value] * 3 if hasattr(rule, 'at_least') else value}
                    for engine, result in answers(modality, payload):
                        report = result['clinical_report']
                        found = any(f['direction'] in {'risk_up', 'quality_warn'} and f['factor'] != 'HbA1c Not Given'
                                    for f in report['risk_factors'])  # fmt: skip
                        named = f'very {side} {name}' in report.get('readings_without_limit', [])
                        with self.subTest(engine=engine, name=name, side=side):
                            self.assertTrue(found or named or result['risk_tier'] in TIERS[2:] or name in report.get('readings_not_scored', []))
                            if named:
                                self.assertIn(f'very {side} {name}', result['fhir_diagnostic_report']['conclusion'])

    def test_low_is_no_title_when_nothing_was_reached(self):
        for modality, calm in self.CALM.items():
            for engine, result in answers(modality, calm):
                report = result['clinical_report']
                self.assertNotIn('LOW', report.get('primary_classification', ''), engine)
                self.assertIn(hosted_readings.NOTHING_REACHED_NOTE, report['summary'])

    def test_what_is_stored_still_names_it(self):
        result = hosted('clinical_lab_panel', {'systolic_bp_mmhg': 57, 'egfr_ml_min': 90})
        report, fhir = hosted_engine.strip_echoed_inputs(
            result['clinical_report'], result['fhir_diagnostic_report'],
            risk_tier=result['risk_tier'], risk_score=result['risk_score'],
        )  # fmt: skip
        for text in ('Systolic Blood Pressure is below range', 'very high egfr_ml_min'):
            self.assertIn(text, report['summary'])
            self.assertIn(text, fhir['conclusion'])
        self.assertNotIn('57', json.dumps([report, fhir]))
        stored = strip_readings(edge('clinical_lab_panel', {'spo2_pct': 98})['fhir_diagnostic_report'])
        self.assertIn(hosted_readings.NOTHING_REACHED_NOTE, stored['conclusion'])
        stored = strip_readings(edge('clinical_lab_panel', {'spo2_pct': 81})['fhir_diagnostic_report'])
        self.assertNotIn('Oxygen', json.dumps(stored))
        self.assertNotIn('spo2_pct', json.dumps(stored))


class ReassuringWordsTests(EngineReadingsTestCase):
    """The rules have no limit for many dangerous values, so only a checked range may sound reassuring."""

    WORDS = re.compile(
        r'\bnormal|normo|target.range|within|routine|no high-priority|no acute|borderline|reference (range|band)|'
        r'healthy|unremarkable|\bstable|reassur|no concern|good|satisfactory|acceptable|clear\b',
        re.IGNORECASE,
    )
    # The only texts that may use such a word, each with the reading and the range it speaks about.
    CHECKED = {
        'Within reference resting rate band (50-110 BPM).': ('heart_rate_bpm', 50, 110),
        'Borderline Glycemia (Prediabetes Band)': ('hba1c_pct', 5.7, 6.4999),
    }
    # A new neutral finding fails here until somebody has decided when it may be shown.
    NEUTRAL = {hosted_readings.NOTHING_REACHED, 'Ventricular Rate', 'Longitudinal HbA1c'}

    def check(self, modality, payload):
        for engine, result in answers(modality, payload):
            text = everything_said(result)
            for allowed, (name, low, high) in self.CHECKED.items():
                value = result['clinical_report']['metrics'].get(name)
                if value is not None and low <= value <= high:
                    text = text.replace(allowed, '')
            found = self.WORDS.search(text)
            where = (engine, modality, payload)
            self.assertIsNone(found, f'{where}: {found and text[max(0, found.start() - 60) : found.end() + 60]}')
            for factor in result['clinical_report']['risk_factors']:
                if factor['direction'] == 'neutral':
                    self.assertIn(factor['factor'], self.NEUTRAL, where)

    def test_every_main_reading_from_end_to_end(self):
        """Alone, and every other reading next to a calm main reading."""
        for modality, table in hosted_readings.READINGS.items():
            calm = {'unit': 'mmol/L'} if modality == 'glycemic_metabolic' else {}
            first = next(name for name, rule in table.items() if rule.main)
            for name, rule in table.items():
                base = calm if rule.main else {**calm, first: table[first].reference}
                if not hasattr(rule, 'low'):
                    for flag in (True, False):
                        self.check(modality, {**base, name: flag})
                    continue
                high = 35 if name in hosted_readings.GLUCOSE_SERIES else rule.high
                values = {rule.low + (high - rule.low) * step / 150 for step in range(151)}
                values |= {rule.reference} if rule.reference is not None else set()
                for value in values:
                    self.check(modality, {**base, name: [value] * 3 if hasattr(rule, 'at_least') else value})

    def test_a_complete_calm_request_and_each_reading_at_its_ends(self):
        for modality in COMPLETE:
            table = {n: r for n, r in hosted_readings.READINGS[modality].items() if getattr(r, 'reference', None) is not None}
            calm = {name: rule.reference for name, rule in table.items()}
            if modality == 'glycemic_metabolic':
                calm['unit'] = 'mmol/L'
            self.check(modality, calm)
            for name, rule in table.items():
                for value in (rule.low, rule.high) if hasattr(rule, 'low') else (True, False):
                    self.check(modality, {**calm, name: value})

    def test_a_finding_is_named_before_a_calm_rhythm(self):
        for reading, label in (
            ({'qtc_ms': 600}, 'QTc Prolongation'), ({'qrs_duration_ms': 200}, 'QRS Widening'),
            ({'pr_interval_ms': 400}, 'PR Interval Prolongation'), ({'qtc_ms': 300}, 'QTc Interval Below Range'), ({'qrs_duration_ms': 40}, hosted_readings.NOTHING_REACHED),
        ):  # fmt: skip
            report = hosted('ecg_biosignal', {'heart_rate_bpm': 72, 'irregular_rhythm': False, **reading})['clinical_report']
            self.assertEqual(report['primary_classification'], label)

    def test_a_high_hba1c_is_never_called_borderline(self):
        for value in (6.5, 8, 10, 12, 14, 30):
            for engine, result in answers('glycemic_metabolic', {'hba1c_pct': value}):
                self.assertNotIn('orderline', everything_said(result), (engine, value))
