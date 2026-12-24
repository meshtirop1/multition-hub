"""Replace numeric stored risk_factors[].impact values with broad bands (low, moderate, high).

Runs in short batches outside a single transaction so existing rows are scrubbed without holding
long locks on deployments_inferencejob. Reversing is a no-op because discarded precision is not kept.
"""

from django.db import migrations, transaction

BATCH_SIZE = 500
BANDS = frozenset({'low', 'moderate', 'high'})


def _bucket_impact(value) -> str:
    if isinstance(value, str) and value in BANDS:
        return value
    try:
        magnitude = abs(float(value))
    except (TypeError, ValueError):
        return 'low'
    if magnitude >= 0.30:
        return 'high'
    if magnitude >= 0.15:
        return 'moderate'
    return 'low'


def bucket_stored_factor_impacts(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    InferenceJob = apps.get_model('deployments', 'InferenceJob')
    last_pk = None
    while True:
        qs = InferenceJob.objects.using(db_alias).order_by('pk')
        if last_pk is not None:
            qs = qs.filter(pk__gt=last_pk)
        batch = list(qs.only('pk', 'clinical_report')[:BATCH_SIZE])
        if not batch:
            break
        last_pk = batch[-1].pk
        to_update = []
        for job in batch:
            report = job.clinical_report
            if not isinstance(report, dict):
                continue
            factors = report.get('risk_factors')
            if not isinstance(factors, list) or not factors:
                continue
            changed = False
            new_factors = []
            for factor in factors:
                if isinstance(factor, dict) and 'impact' in factor:
                    band = _bucket_impact(factor['impact'])
                    if factor['impact'] != band:
                        factor = {**factor, 'impact': band}
                        changed = True
                new_factors.append(factor)
            if changed:
                job.clinical_report = {**report, 'risk_factors': new_factors}
                to_update.append(job)
        if to_update:
            with transaction.atomic(using=db_alias):
                InferenceJob.objects.using(db_alias).bulk_update(to_update, ['clinical_report'], batch_size=100)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('deployments', '0013_inferencejob_retained_input_index'),
    ]

    operations = [
        migrations.RunPython(bucket_stored_factor_impacts, migrations.RunPython.noop),
    ]
