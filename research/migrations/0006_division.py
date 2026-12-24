import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('divisions', '0002_seed_divisions'),
        ('research', '0005_payment_transaction_expired_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='researchstudy',
            name='division',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='research_studies', to='divisions.division'),
        ),
    ]
