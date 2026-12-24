import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('divisions', '0002_seed_divisions'),
        ('workspace', '0002_budgetcategory_applicant_expenserecord_meeting_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='department',
            name='division',
            field=models.ForeignKey(blank=True, help_text='Leave empty for a department that serves the whole Multition group.', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='departments', to='divisions.division'),
        ),
    ]
