import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('divisions', '0002_seed_divisions'),
        ('publishing', '0008_publication_doi_submitted_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='journal',
            name='division',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='journals', to='divisions.division'),
        ),
    ]
