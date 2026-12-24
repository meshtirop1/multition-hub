"""
The kinds of data an AI model package works on. This is the one place that says which of them are medical.

To add a kind, add it to ``Kind`` and to one group in ``GROUPS``, and make a migration. A kind that is in no group, or
that nobody knows, counts as medical, so that a forgotten line makes the rules stricter and never looser.

A regulated division lists medical kinds only, and every other division lists none. The rule about a package is in
``deployments.package_rules``.
"""

from __future__ import annotations

from django.db import models


class Kind(models.TextChoices):
    ECG_BIOSIGNAL = 'ecg_biosignal', 'Cardiac / ECG Biosignals'
    GLYCEMIC_METABOLIC = 'glycemic_metabolic', 'Blood Sugar / CGM & Cardiometabolic'
    CHEST_XRAY_DICOM = 'chest_xray_dicom', 'Medical Scans & X-Ray Triage (DICOM)'
    CLINICAL_LAB_PANEL = 'clinical_lab_panel', 'Multi-Biomarker Lab & Risk Panel'
    MULTIMODAL_RISK = 'multimodal_risk', 'Multimodal Clinical Risk Stratification'

    FIELD_PICTURES = 'field_pictures', 'Pictures of crops, animals or land, from a drone or a phone'
    SENSOR_WEATHER = 'sensor_weather', 'Tables of sensor and weather readings'
    ROAD_COUNTS = 'road_counts', 'Counts from road video'
    VEHICLE_TRIPS = 'vehicle_trips', 'Tables of vehicles and trips'
    BOOKINGS_VISITORS = 'bookings_visitors', 'Tables of bookings and visitor numbers'
    GUEST_COMMENTS = 'guest_comments', 'Comments of guests'
    GENERAL_TABLE = 'general_table', 'Other tables, not medical'
    GENERAL_PICTURES = 'general_pictures', 'Other pictures, not medical'

    # For the test model of ai_cloud. Every division may have it, and the inference engine refuses it.
    TECHNICAL_TEST = 'technical_test', 'Technical test, not medical'


MEDICAL_GROUP = 'Medical, for regulated divisions only'
# How forms sort them. The names only help to find a kind: apart from the medical ones, any division may use any kind.
GROUPS = {
    MEDICAL_GROUP: (
        Kind.ECG_BIOSIGNAL, Kind.GLYCEMIC_METABOLIC, Kind.CHEST_XRAY_DICOM, Kind.CLINICAL_LAB_PANEL,
        Kind.MULTIMODAL_RISK,
    ),
    'Agriculture': (Kind.FIELD_PICTURES, Kind.SENSOR_WEATHER),
    'Transport': (Kind.ROAD_COUNTS, Kind.VEHICLE_TRIPS),
    'Tourism': (Kind.BOOKINGS_VISITORS, Kind.GUEST_COMMENTS),
    'Any other work': (Kind.GENERAL_TABLE, Kind.GENERAL_PICTURES),
    'Test': (Kind.TECHNICAL_TEST,),
}
NOT_MEDICAL = frozenset(
    str(kind) for name, kinds in GROUPS.items() if name != MEDICAL_GROUP for kind in kinds
)


def is_medical(kind: str) -> bool:
    return kind not in NOT_MEDICAL


def division_problem(division, kind: str) -> str:
    """Why a package of this division cannot have this kind of data. Empty when it can."""
    if kind == Kind.TECHNICAL_TEST or is_medical(kind) == division.is_regulated:
        return ''
    if division.is_regulated:
        return f'{division} is a regulated division. Its packages work on medical data, or are the technical test.'
    return f'{division} is not a regulated division, so its packages cannot work on medical data.'


def grouped_choices() -> list:
    return [(name, [(kind.value, kind.label) for kind in kinds]) for name, kinds in GROUPS.items()]
