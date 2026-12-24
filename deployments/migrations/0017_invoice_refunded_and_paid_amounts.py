from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('deployments', '0016_technical_test_modality'),
    ]

    operations = [
        migrations.AddField(
            model_name='deploymentinvoice',
            name='exchange_rate',
            field=models.DecimalField(blank=True, decimal_places=8, help_text='Units of the paid currency for one unit of the invoice currency.', max_digits=18, null=True),
        ),
        migrations.AddField(
            model_name='deploymentinvoice',
            name='paid_amount',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=14, null=True),
        ),
        migrations.AddField(
            model_name='deploymentinvoice',
            name='paid_currency',
            field=models.CharField(blank=True, max_length=8),
        ),
        migrations.AlterField(
            model_name='deploymentinvoice',
            name='status',
            field=models.CharField(choices=[('draft', 'Draft'), ('issued', 'Issued (Awaiting Payment)'), ('paid', 'Paid & Settled'), ('overdue', 'Overdue'), ('refunded', 'Refunded'), ('void', 'Void / Cancelled')], default='issued', max_length=16),
        ),
    ]
