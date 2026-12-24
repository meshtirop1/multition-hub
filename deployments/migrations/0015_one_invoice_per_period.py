"""One invoice per client and period, not counting void ones. Changes no invoice: doubles stop it with a list."""

from django.db import migrations, models
from django.db.models import Count


def refuse_doubles(apps, schema_editor):
    DeploymentInvoice = apps.get_model('deployments', 'DeploymentInvoice')
    invoices = DeploymentInvoice.objects.using(schema_editor.connection.alias).exclude(status='void')
    period = ('deployment_id', 'billing_period_start', 'billing_period_end')
    doubles = invoices.order_by().values(*period).annotate(number=Count('pk')).filter(number__gt=1)
    lines = []
    for double in doubles:
        same = invoices.filter(**{name: double[name] for name in period}).select_related('deployment').order_by('created_at')
        numbers = ', '.join(f'{invoice.invoice_number} ({invoice.status})' for invoice in same)
        lines.append(
            f'  {same[0].deployment.client_code}, {double["billing_period_start"]} to {double["billing_period_end"]}: {numbers}'
        )
    if lines:
        raise RuntimeError(
            'Some clients have more than one invoice for the same period. Nothing was changed. Keep one of each and '
            'set the others to void, then run the migration again:\n' + '\n'.join(sorted(lines))
        )


class Migration(migrations.Migration):
    dependencies = [
        ('deployments', '0014_bucket_stored_factor_impacts'),
    ]

    operations = [
        migrations.RunPython(refuse_doubles, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='deploymentinvoice',
            constraint=models.UniqueConstraint(
                condition=models.Q(('status', 'void'), _negated=True),
                fields=('deployment', 'billing_period_start', 'billing_period_end'),
                name='one_invoice_per_client_and_period',
                violation_error_message='This client already has an invoice for this period. Void it first.',
            ),
        ),
    ]
