"""
The built-in test model: it puts the rows of a small table in order by a fixed formula.

It is not medical, it learned from nothing, and its package is never public and never for sale. It is there to try
out the machinery with a file whose right answers are known.
"""

from __future__ import annotations

from ai_cloud import shapes
from deployments.models import ModelPackage
from ml_pipelines.table_order import FORMULA, NAME, build_table_order

NOTICE = 'TEST ONLY. A fixed formula puts rows in order. No trained model, not medical, not for any decision.'
MAX_ROWS = 100
INPUT = [{
    'name': 'rows', 'type': shapes.TABLE, 'columns': [
        {'name': 'first', 'type': shapes.NUMBER, 'min': 0, 'max': 100},
        {'name': 'second', 'type': shapes.NUMBER, 'min': 0, 'max': 100},
    ],
}]
OUTPUT = [{
    'name': 'order', 'type': shapes.TABLE, 'columns': [
        {'name': 'position', 'type': shapes.WHOLE, 'min': 1, 'max': MAX_ROWS},
        {'name': 'score', 'type': shapes.NUMBER, 'min': 0, 'max': 101},
    ],
}]


def content() -> bytes:
    return build_table_order()


def package_for(division) -> ModelPackage:
    """The package that holds the test releases of a division. Nobody outside the workspace sees it."""
    code = f'TEST-TABLE-{division.pk}'
    package, _ = ModelPackage.objects.get_or_create(code=code, defaults={
        'division': division, 'slug': code.lower(), 'name': NAME,
        'modality': ModelPackage.Modality.TECHNICAL_TEST, 'description': f'{NOTICE} {FORMULA}.',
        'is_active': False, 'is_for_sale': False, 'artifact_size_mb': 1,
        'available_for_hosted_rent': False, 'available_for_onprem_buy': False, 'available_for_oem_hardware': False,
        'monthly_rent_usd': 0, 'price_per_1k_calls_usd': 0, 'perpetual_buy_usd': 0, 'oem_per_device_usd': 0,
    })
    return package
