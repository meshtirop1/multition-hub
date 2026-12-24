"""
Stop storing what clients submit for analysis.

Every existing job gets a fingerprint of its input, then the input is deleted and the readings repeated
in its reports are removed. This cannot be undone, on purpose: reversing brings back an empty column,
not the data.
"""

import deployments.models
from django.db import migrations, models

BATCH_SIZE = 500
REPORT_FIELDS = (
    'model_reference',
    'uncertainty_interval',
    'recommended_clinical_actions',
    'safety_disclaimer',
)
FACTOR_FIELDS = ('factor', 'impact', 'direction', 'detail')


def _strip_reports(job):
    """A frozen copy of deployments.engine.strip_echoed_inputs, so later edits there cannot change this step."""
    old, fhir = job.clinical_report or {}, job.fhir_diagnostic_report or {}
    if not old:
        return {}, {}
    classification = old.get('primary_classification', '')
    scan_type = (old.get('metrics') or {}).get('scan_type')
    if scan_type:
        classification = classification.replace(scan_type, 'Scan', 1)
    summary = f'{classification} (Risk Tier: {job.risk_tier.upper()}, Score: {job.risk_score:.2f}).'
    report = {key: old[key] for key in REPORT_FIELDS if key in old}
    report['primary_classification'] = classification
    report['summary'] = summary
    report['risk_factors'] = [
        {key: factor[key] for key in FACTOR_FIELDS if key in factor} for factor in old.get('risk_factors', [])
    ]
    if fhir:
        fhir = {
            **fhir,
            'conclusion': summary,
            'contained': [
                {key: value for key, value in obs.items() if key != 'valueString'} for obs in fhir.get('contained', [])
            ],
        }
    return report, fhir


def fingerprint_and_delete_inputs(apps, schema_editor):
    from deployments.licensing import fingerprint_payload

    jobs = apps.get_model('deployments', 'InferenceJob').objects.using(schema_editor.connection.alias)
    pks = list(jobs.order_by('pk').values_list('pk', flat=True).iterator(chunk_size=BATCH_SIZE))
    for start in range(0, len(pks), BATCH_SIZE):
        batch = list(jobs.filter(pk__in=pks[start : start + BATCH_SIZE]))
        for job in batch:
            job.input_fingerprint = fingerprint_payload(job.input_summary or {})
            # Emptied as well as dropped: PostgreSQL keeps a dropped column's bytes in rows it has not rewritten.
            job.input_summary = {}
            job.clinical_report, job.fhir_diagnostic_report = _strip_reports(job)
            if job.error_message:
                # Old messages were the raw exception text, which could quote a reading.
                job.error_message = 'The analysis could not be completed.'
        jobs.bulk_update(
            batch,
            ['input_fingerprint', 'input_summary', 'clinical_report', 'fhir_diagnostic_report', 'error_message'],
            batch_size=100,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('deployments', '0003_alter_invoicelineitem_category'),
    ]

    operations = [
        migrations.AddField(
            model_name='clientdeployment',
            name='input_retention_until',
            field=models.DateField(blank=True, help_text='Leave empty and we store none of the data this client submits. Set a date only if the client has asked us in writing to keep it: we then keep an encrypted copy and delete it on that date. One year at most.', null=True, validators=[deployments.models.validate_input_retention_date], verbose_name='keep submitted data until'),
        ),
        migrations.AddField(
            model_name='inferencejob',
            name='input_fingerprint',
            field=models.CharField(blank=True, help_text='Keyed hash of the submitted data. The data itself is not stored.', max_length=64),
        ),
        migrations.AddField(
            model_name='inferencejob',
            name='retained_input',
            field=models.TextField(blank=True, editable=False, help_text='Encrypted copy of the submitted data. Empty unless the client opted in; deleted on their end date.', null=True),
        ),
        migrations.RunPython(fingerprint_and_delete_inputs, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name='inferencejob',
            name='input_summary',
        ),
    ]
