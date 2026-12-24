"""Set billable_units to 0 on past inference jobs made with a test API key.

Sandbox rows (no API key) and existing invoices are left untouched. Reversing is a no-op.
"""

from django.db import migrations


def zero_test_key_billable_units(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    InferenceJob = apps.get_model('deployments', 'InferenceJob')
    DeploymentApiKey = apps.get_model('deployments', 'DeploymentApiKey')
    test_keys = DeploymentApiKey.objects.using(db_alias).filter(key_prefix__startswith='mht_test_')
    InferenceJob.objects.using(db_alias).filter(api_key__in=test_keys, billable_units__gt=0).update(
        billable_units=0
    )


class Migration(migrations.Migration):

    dependencies = [
        ('deployments', '0010_division_required'),
    ]

    operations = [
        migrations.RunPython(zero_test_key_billable_units, migrations.RunPython.noop),
    ]
