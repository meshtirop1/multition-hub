"""
Nothing changes on the way forward: applications that recruiters already have stay with them, paid or not.

On the way back the older code does not know applications that wait for their fee, nor cancelled positions.
"""

from django.db import migrations
from django.db.models import F


def undo(apps, schema_editor):
    apps.get_model('internships', 'InternshipApplication').objects.filter(status='awaiting_payment').update(
        status='submitted', submitted_at=F('fee_charged_at')
    )
    apps.get_model('internships', 'InternshipOpportunity').objects.filter(status='cancelled').update(status='archived')


class Migration(migrations.Migration):

    dependencies = [
        ('internships', '0008_application_fees'),
    ]

    operations = [migrations.RunPython(migrations.RunPython.noop, undo)]
