import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('internships', '0006_existing_rows_to_health'),
    ]

    operations = [
        migrations.AlterField(
            model_name='internshipprogram',
            name='division',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='internship_programs', to='divisions.division'),
        ),
    ]
