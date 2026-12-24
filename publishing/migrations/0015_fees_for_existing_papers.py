"""
Fees for papers that existed before fee rules.

A paper that was already sent is never charged automatically, so nobody finds a bill they were not told about.
A draft is charged like a new paper, because the author sees the fee before sending it.
"""

from django.db import migrations


def apply(apps, schema_editor):
    apps.get_model('publishing', 'Manuscript').objects.filter(status='draft').update(set_fees_apply=True)


def undo(apps, schema_editor):
    """
    The older code does not know cancelled invoices, so they become waived ones: nothing is owed either way.
    A paper that waits for its submission fee stays a draft, which the author can send again.
    """
    apps.get_model('publishing', 'PublishingFeeInvoice').objects.filter(status='void').update(
        status='waived', waiver_reason='Cancelled because the paper was stopped.'
    )


class Migration(migrations.Migration):

    dependencies = [
        ('publishing', '0014_paper_fees'),
    ]

    operations = [migrations.RunPython(apply, undo)]
