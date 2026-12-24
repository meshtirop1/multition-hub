from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('research', '0011_model_checks_are_signed'),
    ]

    operations = [
        migrations.AddField(
            model_name='paymenttransaction',
            name='exchange_rate',
            field=models.DecimalField(blank=True, decimal_places=8, help_text='Units of the paid currency for one unit of the fee currency.', max_digits=18, null=True),
        ),
        migrations.AddField(
            model_name='paymenttransaction',
            name='paid_amount',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=14, null=True),
        ),
        migrations.AddField(
            model_name='paymenttransaction',
            name='paid_currency',
            field=models.CharField(blank=True, max_length=8),
        ),
    ]
