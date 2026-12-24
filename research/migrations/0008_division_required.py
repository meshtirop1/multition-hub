import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('research', '0007_existing_rows_to_health'),
    ]

    operations = [
        migrations.AlterField(
            model_name='researchstudy',
            name='division',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='research_studies', to='divisions.division'),
        ),
    ]
