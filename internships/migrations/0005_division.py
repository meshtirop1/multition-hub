import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('divisions', '0002_seed_divisions'),
        ('internships', '0004_alter_internshipapplication_fee_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='internshipprogram',
            name='division',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='internship_programs', to='divisions.division'),
        ),
    ]
