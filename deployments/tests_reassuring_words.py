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
        lowest = hosted_readings.ABOVE_RANGE_LOWEST_SCORE
        for tier in (hosted_engine._tier_from_score, edge_engine._tier):
            self.assertEqual((tier(lowest), tier(lowest - 0.0001)), ('elevated', 'moderate'))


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
            ({'pr_interval_ms': 400}, 'PR Interval Prolongation'), ({'qtc_ms': 250}, hosted_readings.NOTHING_REACHED),
        ):  # fmt: skip
            report = hosted('ecg_biosignal', {'heart_rate_bpm': 72, 'irregular_rhythm': False, **reading})['clinical_report']
            self.assertEqual(report['primary_classification'], label)

    def test_a_high_hba1c_is_never_called_borderline(self):
        for value in (6.5, 8, 10, 12, 14, 30):
            for engine, result in answers('glycemic_metabolic', {'hba1c_pct': value}):
                self.assertNotIn('orderline', everything_said(result), (engine, value))
