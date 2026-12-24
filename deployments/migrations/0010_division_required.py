import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('deployments', '0009_existing_rows_to_health'),
    ]

    operations = [
        migrations.AlterField(
            model_name='modelpackage',
            name='division',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='model_packages', to='divisions.division'),
        ),
    ]
