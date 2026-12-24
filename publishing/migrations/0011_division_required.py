import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('publishing', '0010_existing_rows_to_health'),
    ]

    operations = [
        migrations.AlterField(
            model_name='journal',
            name='division',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='journals', to='divisions.division'),
        ),
    ]
