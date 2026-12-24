"""
Which readings each modality takes, and the only way the engines read them from a request.

The hosted service uses deployments/readings.py and the edge appliance uses multition_edge/readings.py.
The two files are the same, because the edge appliance runs without Django and is shipped alone. Change
one, copy it over the other, and the test in deployments/tests_unreadable_readings.py stays green.

Rules:
  - A reading that was sent must be a finite number that can be measured at all. Otherwise the request is
    refused with the name of the reading. It is never replaced, and the message never repeats the value.
  - null, a missing name and an empty list mean "not given". The rules then use the reference value below,
    and the report must name that reading (see Readings.not_given).
  - A reading that was sent but does not count in the score is named in the report too. Fields with a name
    we do not know are counted, and their names are never repeated.
  - The unit of a glucose reading is never guessed from its size. The engines get mmol/L.
  - Without any main reading there is nothing to analyse, so the request is refused.

The limits below say what can be measured at all, with room to spare. They are not normal ranges and
must not be used as clinical thresholds.
"""

from __future__ import annotations

import math
import operator
from dataclasses import dataclass
from typing import Any

MG_DL_PER_MMOL_L = 18.0182
NOTE_FHIR_URLS = {
    'readings_not_given': 'https://multition.com/fhir/StructureDefinition/readings-not-given',
    'readings_not_scored': 'https://multition.com/fhir/StructureDefinition/readings-not-scored',
    'unknown_fields_count': 'https://multition.com/fhir/StructureDefinition/unknown-fields-count',
    'readings_beyond_limits': 'https://multition.com/fhir/StructureDefinition/readings-beyond-limits',
    'readings_without_limit': 'https://multition.com/fhir/StructureDefinition/readings-without-limit',
}


ANALYSIS_PAUSED_MESSAGE = (
    'The analysis of health readings is paused, so there is no result. Please have a clinician judge the readings.'
)


class AnalysisPaused(RuntimeError):
    """CLINICAL_ANALYSIS_ENABLED is off, in the hosted service or on the edge appliance."""


class ReadingsRefused(ValueError):
    """The request cannot be analysed. Holds the names of the readings at fault, never their values."""

    def __init__(self, message: str, fields: tuple[str, ...]):
        super().__init__(message)
        self.fields = fields


def finite_number(raw: Any) -> float | None:
    """A number, or text holding one such as "72". True and False are not numbers."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    if isinstance(raw, str) and '_' in raw:  # Python reads "7_2" as 72
        return None
    try:
        value = float(raw)
    except (ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


@dataclass(frozen=True)
class Number:
    """
    One measured number. ``main`` marks a finding that both engines score. ``other_form_of`` names the
    reading that this one is another way to send.
    """

    low: float
    high: float
    unit: str
    reference: float | None = None
    main: bool = False
    other_form_of: str = ''

    def read(self, name: str, raw: Any) -> tuple[Any, str]:
        """Return (value, problem). The problem is empty when the value can be used."""
        value = finite_number(raw)
        if value is None or not self.low <= value <= self.high:
            return None, f'{name} must be a number from {self.low:g} to {self.high:g}{self.unit and " " + self.unit}.'
        return value, ''


@dataclass(frozen=True)
class NumberList:
    """A list of measured numbers. One bad item refuses the list, because dropping it would hide it."""

    low: float
    high: float
    unit: str
    at_least: int = 1
    main: bool = False
    other_form_of: str = ''
    reference: None = None

    def read(self, name: str, raw: Any) -> tuple[Any, str]:
        if not isinstance(raw, list):
            return None, f'{name} must be a list of numbers.'
        item_rule = Number(self.low, self.high, self.unit)
        values = []
        for position, item in enumerate(raw, start=1):
            value, problem = item_rule.read(f'{name} item {position}', item)
            if problem:
                return None, problem
            values.append(value)
        if len(values) < self.at_least:
            return None, f'{name} must hold at least {self.at_least} values.'
        return values, ''


@dataclass(frozen=True)
class Flag:
    """True or false, also as 1, 0, "true" or "false"."""

    reference: bool = False
    main: bool = False
    other_form_of: str = ''

    def read(self, name: str, raw: Any) -> tuple[Any, str]:
        text = raw.strip().lower() if isinstance(raw, str) else raw
        if isinstance(text, (bool, int, str)):
            for value, forms in ((True, (1, 'true')), (False, (0, 'false'))):
                if text in forms:
                    return value, ''
        return None, f'{name} must be true or false.'


ECG_READINGS = {
    'heart_rate_bpm': Number(10, 400, 'BPM', reference=72.0, main=True),
    # The rhythm rules do not count an interval shorter than 200 ms (300 BPM), and need three.
    'rr_intervals_ms': NumberList(200, 10000, 'ms', at_least=3, main=True),
    'pr_interval_ms': Number(20, 1000, 'ms', reference=160.0),
    'qrs_duration_ms': Number(20, 500, 'ms', reference=88.0),
    'qtc_ms': Number(100, 1000, 'ms', reference=410.0),
    'st_deviation_mm': Number(-30, 30, 'mm', reference=0.0),
    'irregular_rhythm': Flag(),
}

GLYCEMIC_READINGS = {
    'fasting_glucose_mmol': Number(0.1, 150, 'mmol/L', reference=5.6, main=True),
    'fasting_glucose_mgdl': Number(2, 2700, 'mg/dL', main=True, other_form_of='fasting_glucose_mmol'),
    'hba1c_pct': Number(1, 30, '%', reference=5.8, main=True),
    'glucose_readings_24h': NumberList(0.1, 2700, 'mg/dL or mmol/L', main=True),
    'glucose_readings': NumberList(0.1, 2700, 'mg/dL or mmol/L', main=True, other_form_of='glucose_readings_24h'),
    'resting_hr_bpm': Number(10, 400, 'BPM', reference=74.0),
    'systolic_bp_mmhg': Number(20, 400, 'mmHg', reference=122.0),
    'bmi': Number(5, 250, 'kg/m2', reference=24.5),
}

# "unit" is the unit of the glucose readings. It is compared in lower case and without spaces.
GLUCOSE_UNITS = {'mg/dl': 'mg/dL', 'mgdl': 'mg/dL', 'mmol/l': 'mmol/L', 'mmol': 'mmol/L'}
GLUCOSE_SERIES = ('glucose_readings_24h', 'glucose_readings')

# Rules that replace those above. None is for a request without a unit: see _glucose_in_mmol.
GLYCEMIC_READINGS_BY_UNIT = {
    None: {'fasting_glucose_mmol': Number(0.1, 2700, 'mg/dL or mmol/L')},
    'mg/dL': {
        'fasting_glucose_mmol': Number(2, 2700, 'mg/dL'),
        **dict.fromkeys(GLUCOSE_SERIES, NumberList(2, 2700, 'mg/dL, the unit that was sent')),
    },
    'mmol/L': dict.fromkeys(GLUCOSE_SERIES, NumberList(0.1, 35, 'mmol/L, the unit that was sent')),
}
# Without a unit, a value above this in the field named for mmol/L is more likely to be mg/dL.
FASTING_NO_UNIT_LIMIT = 35
# With mg/dL, a value up to this in the field named for mmol/L is more likely to be mmol/L.
FASTING_MMOL_NAME_LIMIT = 30

@dataclass(frozen=True)
class Limit:
    """At or beyond ``value``, as ``sign`` says, a reading is named and the tier is at least "elevated"."""

    reading: str
    sign: str
    value: float
    source: str
    read: str = '2026-12-24'  # when we opened and read the source
    percent: int = 0  # in a list, this share of the items must be beyond the value; 0 means that one item is enough

    @property
    def side(self) -> str:
        return 'Above' if '>' in self.sign else 'Below'

    def reached(self, measured: Any) -> bool:
        items = measured if isinstance(measured, list) else [measured]
        beyond = sum(COMPARE[self.sign](item, self.value) for item in items)
        return beyond > 0 and beyond * 100 >= self.percent * len(items)


COMPARE = {'<': operator.lt, '<=': operator.le, '>': operator.gt, '>=': operator.ge}

# INTERIM LIMITS, NOT CONFIRMED BY A CLINICIAN (HAZ-08 and HAZ-09 in docs/regulatory/PPB_SAMD_READINESS_ANNEX.md).
# Until a clinician decides, a reading beyond a limit is never below the tier "elevated". There is no finer grading.
# Only a limit whose source was opened and read is here.
NEWS2 = 'Royal College of Physicians, National Early Warning Score (NEWS) 2, 2017, chart 1, a score of 3'
CGM_TARGETS = 'Battelino T, et al. Diabetes Care 2019;42(8):1593-1603, doi:10.2337/dci19-0028, table 3'
CDC_KETOACIDOSIS = 'CDC, About Diabetic Ketoacidosis, May 15, 2024: test for ketones at 250 mg/dL or above'
SHORT_QT = 'Cleveland Clinic Journal of Medicine 2020;87(7):398: short below 350 ms in men and 360 ms in women'
LONG_QT = 'Drew BJ, et al. Prevention of torsade de pointes in hospital settings, AHA/ACCF 2010, PMC3057430'
CDC_BMI = 'CDC, Adult BMI Categories: class 3 obesity'
KDIGO = 'KDIGO 2024 Clinical Practice Guideline for CKD, table 2: G5, kidney failure'
CRP_NICE = 'NICE CG191, as given by the Royal College of Physicians, April 27, 2017: offer antibiotics above 100 mg/L'
FLEISCHNER = 'Fleischner Society 2017, as given in American Family Physician, March 2023, table 5: solid nodules over 8 mm'
LIMITS = (
    # The table has no target for one fasting value, so that one uses the top of the range.
    Limit('fasting_glucose_mmol', '>', 10.0, CGM_TARGETS),
    Limit('glucose_readings_24h', '>', 10.0, CGM_TARGETS, percent=25),
    # The table allows up to 5% of the readings above 13.9 mmol/L, which would hide one reading of 33 among many.
    Limit('glucose_readings_24h', '>=', 250 / MG_DL_PER_MMOL_L, CDC_KETOACIDOSIS),
    Limit('fasting_glucose_mmol', '<', 3.0, CGM_TARGETS),
    Limit('glucose_readings_24h', '<', 3.0, CGM_TARGETS),
    Limit('systolic_bp_mmhg', '<=', 90, NEWS2),
    Limit('systolic_bp_mmhg', '>=', 220, NEWS2),
    Limit('heart_rate_bpm', '<=', 40, NEWS2),
    Limit('heart_rate_bpm', '>=', 131, NEWS2),
    Limit('resting_hr_bpm', '<=', 40, NEWS2),
    Limit('resting_hr_bpm', '>=', 131, NEWS2),
    Limit('spo2_pct', '<=', 91, NEWS2),
    # A request does not say whether the person is a man or a woman, so the more careful limit is used.
    Limit('qtc_ms', '<', 360, SHORT_QT),
    Limit('qtc_ms', '>', 500, LONG_QT),
    Limit('bmi', '>=', 40, CDC_BMI),
    Limit('egfr_ml_min', '<', 15, KDIGO),
    Limit('crp_mg_l', '>', 100, CRP_NICE),
    Limit('suspicious_nodule_mm', '>', 8, FLEISCHNER),
)
LIMIT_LABELS = {
    'fasting_glucose_mmol': 'Glucose',
    'glucose_readings_24h': 'Glucose',
    'systolic_bp_mmhg': 'Systolic Blood Pressure',
    'heart_rate_bpm': 'Heart Rate',
    'resting_hr_bpm': 'Resting Heart Rate',
    'spo2_pct': 'Oxygen Saturation',
    'qtc_ms': 'QTc Interval',
    'bmi': 'BMI',
    'egfr_ml_min': 'eGFR',
    'crp_mg_l': 'CRP',
    'suspicious_nodule_mm': 'Nodule Size',
}
LIMIT_LOWEST_SCORE = 0.42  # where the tier "elevated" starts in both engines
NOT_SCORED_SUFFIX = ' (severity not scored)'

# Dangerous sides for which neither the rules nor the table above have a limit, because no source was found or the
# clinical owner has to choose one. The report names them whenever the reading was given.
WITHOUT_LIMIT = {
    'pr_interval_ms': 'low',
    'qrs_duration_ms': 'low',
    'hba1c_pct': 'low',
    'bmi': 'low',
    'cardiothoracic_ratio': 'low',
    'egfr_ml_min': 'high',
    'ldl_mmol_l': 'low',
}

# Shown when no rule reacts. The rules have no limit for some dangerous values, so no report may call the readings normal, within range or routine.
NOTHING_REACHED = 'No Limit Reached in These Rules'
NOTHING_REACHED_NOTE = 'No limit of these rules was reached, which does not mean that the person is well.'

IMAGING_READINGS = {
    'cardiothoracic_ratio': Number(0.1, 1, '', reference=0.46, main=True),
    'pulmonary_opacity_score': Number(0, 1, '', reference=0.12, main=True),
    'pleural_effusion_score': Number(0, 1, '', reference=0.05, main=True),
    'pneumothorax_score': Number(0, 1, '', reference=0.02, main=True),
    'suspicious_nodule_mm': Number(0, 500, 'mm', reference=0.0),
    'image_quality_snr_db': Number(-50, 150, 'dB', reference=26.0),
}

LAB_READINGS = {
    'egfr_ml_min': Number(0, 300, 'mL/min/1.73m2', reference=92.0, main=True),
    'ldl_mmol_l': Number(0, 50, 'mmol/L', reference=2.8),
    'crp_mg_l': Number(0, 1500, 'mg/L', reference=2.2, main=True),
    'hba1c_pct': Number(1, 30, '%', reference=5.6),
    'spo2_pct': Number(1, 100, '%', reference=98.0, main=True),
    'systolic_bp_mmhg': Number(20, 400, 'mmHg', reference=120.0, main=True),
}

READINGS = {
    'ecg_biosignal': ECG_READINGS,
    'glycemic_metabolic': GLYCEMIC_READINGS,
    'chest_xray_dicom': IMAGING_READINGS,
    'clinical_lab_panel': LAB_READINGS,
    'multimodal_risk': LAB_READINGS,
}
READING_NAMES = tuple(dict.fromkeys(name for table in READINGS.values() for name in table))
OTHER_FORMS = {name: rule.other_form_of for name, rule in GLYCEMIC_READINGS.items() if rule.other_form_of}
# Known fields that hold no reading. "modality" is the DICOM kind of picture, such as CR.
OTHER_FIELDS = frozenset({'unit', 'scan_type', 'modality'})


@dataclass(frozen=True)
class Readings:
    """The readings of one request, with a reference value for each one that was not given."""

    values: dict[str, Any]
    not_given: tuple[str, ...]
    sent: tuple[str, ...] = ()  # names as they were sent
    unused: tuple[str, ...] = ()  # sent, but no engine can use them in this modality or next to the other form
    unknown_fields: int = 0
    rate_from_intervals: bool = False

    def __getitem__(self, name: str) -> Any:
        return self.values[name]

    def given(self, name: str) -> bool:
        return name not in self.not_given

    def _judged(self, name: str) -> bool:
        return name in self.values and self.given(name)

    def metric(self, name: str, value: Any) -> Any:
        """``value`` for the report's metrics, or None when the reading behind it was not given."""
        return value if self.given(name) else None

    def measured(self, *parts: tuple[str, str]) -> str:
        """The text of each part whose reading was given, so a reference value is never quoted as measured."""
        return ', '.join(text for name, text in parts if self.given(name)) or 'Not given'

    def _limits_reached(self) -> list[Limit]:
        return [limit for limit in LIMITS if self._judged(limit.reading) and limit.reached(self._value(limit))]

    def _value(self, limit: Limit) -> Any:
        """The reading, or the heart rate by the intervals if only that one is beyond the limit."""
        value = self[limit.reading]
        if limit.reading == 'heart_rate_bpm' and self._judged('rr_intervals_ms') and not limit.reached(value):
            return 60000.0 * len(self['rr_intervals_ms']) / sum(self['rr_intervals_ms'])
        return value

    def limit_factors(self) -> list[dict[str, Any]]:
        """One factor for each reading, and side, that is beyond an interim limit."""
        measured: dict[str, list[str]] = {}
        for limit in self._limits_reached():
            texts = measured.setdefault(f'{LIMIT_LABELS[limit.reading]} {limit.side} Range', [])
            if (text := self._limit_text(limit)) not in texts:
                texts.append(text)
        return [
            {
                'factor': f'{name}{NOT_SCORED_SUFFIX}',
                'measured': ', '.join(texts),
                'impact': LIMIT_LOWEST_SCORE,  # the score is never below it
                'direction': 'risk_up',
                'detail': f'{_as_sentence(name)}, and these rules do not score how severe it is.',
            }
            for name, texts in measured.items()
        ]

    def _limit_text(self, limit: Limit) -> str:
        value = self._value(limit)
        if limit.reading == 'fasting_glucose_mmol':
            return f'Fasting {value:.1f} mmol/L'
        if isinstance(value, list):
            if limit.side == 'Below':
                return f'min {min(value):.1f} mmol/L'
            percent = sum(item > 10.0 for item in value) * 100 / len(value)
            return f'{percent:.1f}% above 10.0 mmol/L (max {max(value):.1f} mmol/L)'
        unit = next(table[limit.reading].unit for table in READINGS.values() if limit.reading in table)
        return f'{round(value, 1):g}{"" if unit == "%" else " "}{unit}'

    def lowest_score(self, score: float) -> float:
        """The score, raised to the start of "elevated" when a reading is beyond an interim limit."""
        return max(score, LIMIT_LOWEST_SCORE) if self._limits_reached() else score

    def add_notes(self, report: dict[str, Any], not_scored: tuple[str, ...] = ()) -> dict[str, Any]:
        """
        Copy a report and say, there and in its summary, which readings were not given and which were sent but
        did not count, are beyond an interim limit or have no limit. ``not_scored`` names the readings of this
        modality that the engine's score does not use.
        """
        summary = report['summary']
        factors = report['risk_factors']
        if not any(factor['direction'] == 'risk_up' for factor in factors):
            summary = f'{summary} {NOTHING_REACHED_NOTE}'
        beyond = [_as_sentence(factor['factor']) for factor in self.limit_factors()]
        if beyond:
            action = f'{" and ".join(beyond)}: a clinician should review this person promptly.'
            report = {**report, 'recommended_clinical_actions': [action, *report.get('recommended_clinical_actions', [])]}
            counted = {limit.reading for limit in self._limits_reached()}
            not_scored = tuple(name for name in not_scored if name not in counted)
        if self.rate_from_intervals:
            summary = f'{summary} heart_rate_bpm was worked out from rr_intervals_ms.'
            if 'heart_rate_bpm' not in not_scored:
                not_scored = tuple(name for name in not_scored if name != 'rr_intervals_ms')
        ignored = [name for name in self.sent if name in self.unused or OTHER_FORMS.get(name, name) in not_scored]
        notes = {
            'readings_not_given': list(self.not_given),
            'readings_not_scored': ignored,
            'readings_beyond_limits': beyond,
            'readings_without_limit': [f'very {side} {name}' for name, side in WITHOUT_LIMIT.items() if self._judged(name)],
            'unknown_fields_count': self.unknown_fields,
        }
        report = {**report, **{key: value for key, value in notes.items() if value}}
        return {**report, 'summary': f'{summary}{notes_text(report)}'}


def _as_sentence(name: str) -> str:
    """"Glucose is above range" from the name of a factor."""
    label, side, _range = name.removesuffix(NOT_SCORED_SUFFIX).rsplit(' ', 2)
    return f'{label} is {side.lower()} range'


def nothing_reached_factor(measured: str) -> dict[str, Any]:
    return {
        'factor': NOTHING_REACHED,
        'measured': measured,
        'impact': 0.02,
        'direction': 'neutral',
        'detail': 'These rules have no limit for some dangerous values, so this does not mean that the person is well.',
    }


def notes_text(report: dict[str, Any]) -> str:
    """The sentences that follow a summary, or nothing when every reading was given and scored."""
    text = ''
    if names := report.get('readings_not_given'):
        text += f' Not given, so a reference value was used: {", ".join(names)}.'
    if names := report.get('readings_not_scored'):
        text += f' Sent but not used in the score: {", ".join(names)}.'
    if count := report.get('unknown_fields_count'):
        text += ' 1 field with an unknown name was' if count == 1 else f' {count} fields with unknown names were'
        text += ' ignored.'
    for sentence in report.get('readings_beyond_limits', []):
        text += f' {sentence}, and these rules do not score how severe it is.'
    if names := report.get('readings_without_limit'):
        text += f' No limit in these rules for: {", ".join(names)}.'
    return text


def note_extensions(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The same notes as FHIR extensions, as a list to add."""
    extensions = []
    for key, url in NOTE_FHIR_URLS.items():
        if value := report.get(key):
            content = {'valueInteger': value} if isinstance(value, int) else {'valueString': ', '.join(value)}
            extensions.append({'url': url, **content})
    return extensions


def read_readings(modality: str, payload: dict[str, Any]) -> Readings:
    """Read every reading of a modality, or raise ReadingsRefused naming each one that cannot be used."""
    table = READINGS[modality]
    values: dict[str, Any] = {}
    problems: dict[str, str] = {}
    unit = None
    if modality == 'glycemic_metabolic':
        unit, problem = _glucose_unit(payload.get('unit'))
        if problem:
            problems['unit'] = problem
    unit_rules = GLYCEMIC_READINGS_BY_UNIT[unit] if modality == 'glycemic_metabolic' else {}
    for name, rule in table.items():
        raw = payload.get(name)
        if raw is None or (isinstance(rule, NumberList) and raw == []):
            continue
        value, problem = unit_rules.get(name, rule).read(name, raw)
        if problem:
            problems[name] = problem
        else:
            values[name] = value
    if modality == 'glycemic_metabolic':
        _glucose_in_mmol(values, problems, unit)
    if modality == 'chest_xray_dicom' and not isinstance(payload.get('scan_type'), (str, type(None))):
        problems['scan_type'] = 'scan_type must be text.'
    if problems:
        raise ReadingsRefused(
            f'{" ".join(problems.values())} Leave out a reading that was not measured.', tuple(problems)
        )
    main = tuple(name for name, rule in table.items() if rule.main)
    if not any(name in values for name in main):
        raise ReadingsRefused(f'There is no reading to analyse. Send at least one of: {", ".join(main)}.', main)

    unused = {name for name in READING_NAMES if name not in table}
    if 'fasting_glucose_mgdl' in values:
        if 'fasting_glucose_mmol' in values:
            unused.add('fasting_glucose_mgdl')
        values.setdefault('fasting_glucose_mmol', values['fasting_glucose_mgdl'] / MG_DL_PER_MMOL_L)
    if 'glucose_readings' in values:
        if 'glucose_readings_24h' in values:
            unused.add('glucose_readings_24h')
        values['glucose_readings_24h'] = values['glucose_readings']
    rate_from_intervals = 'rr_intervals_ms' in values and 'heart_rate_bpm' not in values
    if rate_from_intervals:
        intervals = values['rr_intervals_ms']
        values['heart_rate_bpm'] = round(60000.0 / (sum(intervals) / len(intervals)), 1)

    not_given = tuple(name for name, rule in table.items() if name not in values and not rule.other_form_of)
    return Readings(
        values={**{name: rule.reference for name, rule in table.items()}, **values},
        not_given=not_given,
        sent=tuple(name for name in dict.fromkeys((*table, *READING_NAMES)) if payload.get(name) not in (None, [])),
        unused=tuple(unused),
        # Counted only: an unknown name is free text from outside and could hold anything.
        unknown_fields=sum(
            1 for name, raw in payload.items() if raw is not None and name not in READING_NAMES and name not in OTHER_FIELDS
        ),
        rate_from_intervals=rate_from_intervals,
    )


def scan_label(payload: dict[str, Any]) -> tuple[str | None, str]:
    """(scan type as sent, name to use in the report). An unknown type is not called a chest X-ray."""
    given = (payload.get('scan_type') or '').strip() or None
    return given, given or 'Scan (type not given)'


def _glucose_unit(raw: Any) -> tuple[str | None, str]:
    """Return (unit, problem). The unit is None when it was not sent."""
    if raw is None:
        return None, ''
    unit = GLUCOSE_UNITS.get(''.join(raw.lower().split())) if isinstance(raw, str) else None
    return unit, '' if unit else 'unit must be mg/dL or mmol/L.'


def _glucose_in_mmol(values: dict[str, Any], problems: dict[str, str], unit: str | None) -> None:
    """Turn the glucose readings into mmol/L, or add a problem when their unit is not certain."""
    if unit == 'mg/dL' and 'fasting_glucose_mmol' in values:
        if values['fasting_glucose_mmol'] <= FASTING_MMOL_NAME_LIMIT:
            problems['fasting_glucose_mmol'] = (
                'fasting_glucose_mmol is named for mmol/L but unit says mg/dL. '
                f'For a value of {FASTING_MMOL_NAME_LIMIT} mg/dL or less, use fasting_glucose_mgdl.'
            )
        values['fasting_glucose_mmol'] /= MG_DL_PER_MMOL_L

    if unit is None and 'unit' not in problems:
        if any(name in values or name in problems for name in GLUCOSE_SERIES):
            problems['unit'] = 'Send unit as mg/dL or mmol/L with a list of glucose readings.'
        elif values.get('fasting_glucose_mmol', 0) > FASTING_NO_UNIT_LIMIT:
            problems['unit'] = (
                f'Send unit as mg/dL or mmol/L with a fasting_glucose_mmol above {FASTING_NO_UNIT_LIMIT}, '
                'or use fasting_glucose_mgdl.'
            )
    if unit == 'mg/dL':
        for name in GLUCOSE_SERIES:
            if name in values:
                values[name] = [item / MG_DL_PER_MMOL_L for item in values[name]]
