import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('divisions', '0002_seed_divisions'),
        ('deployments', '0007_webhook_url_https'),
    ]

    operations = [
        migrations.AddField(
            model_name='modelpackage',
            name='division',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='model_packages', to='divisions.division'),
        ),
    ]
