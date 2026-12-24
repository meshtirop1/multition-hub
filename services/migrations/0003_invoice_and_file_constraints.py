import django.db.models.functions.text
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('services', '0002_unmatched_payments'),
    ]

    operations = [
        migrations.RemoveIndex(
            model_name='projectfile',
            name='services_file_waiting_idx',
        ),
        migrations.RemoveConstraint(
            model_name='serviceinvoice',
            name='services_invoice_once_per_milestone',
        ),
        migrations.AlterField(
            model_name='serviceinvoice',
            name='paid_amount',
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text='What was charged, in the currency it was charged in.',
                max_digits=14,
                null=True,
            ),
        ),
        migrations.AddIndex(
            model_name='projectfile',
            index=models.Index(
                condition=models.Q(('check_status', 'waiting'), ('removed_at__isnull', True)),
                fields=['uploaded_at'],
                name='services_file_waiting_idx',
            ),
        ),
        migrations.AddConstraint(
            model_name='serviceinvoice',
            constraint=models.UniqueConstraint(
                condition=models.Q(('status__in', ['void', 'refunded']), _negated=True),
                fields=('milestone',),
                name='services_invoice_once_per_milestone',
            ),
        ),
        migrations.AddConstraint(
            model_name='serviceinvoice',
            constraint=models.UniqueConstraint(
                django.db.models.functions.text.Lower('payment_reference'),
                condition=models.Q(
                    ('payment_method', 'bank'),
                    models.Q(('payment_reference', ''), _negated=True),
                ),
                name='services_invoice_bank_reference_once',
            ),
        ),
    ]
