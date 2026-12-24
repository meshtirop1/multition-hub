"""
Writes the amounts that are in use today down as approved fee rules, unchanged.

- Every programme gets a rule with its own amount.
- A position gets a rule only when its amount or currency differs from its programme, or it has no programme.
- A journal gets a rule only for an amount above zero. No rule means that nothing is charged automatically,
  which is how journals without an amount work today.
"""

from django.db import migrations
from django.utils import timezone

NOTE = 'Copied unchanged from the amount in use when fee rules were introduced.'


def carry_over(apps, schema_editor):
    FeeRule = apps.get_model('payments', 'FeeRule')
    now = timezone.now()
    common = {'status': 'approved', 'starts_at': now, 'decided_at': now, 'carried_over': True, 'note': NOTE}

    rules, programmes = [], {}
    rows = apps.get_model('internships', 'InternshipProgram').objects.values_list(
        'pk', 'default_application_fee', 'fee_currency'
    )
    for pk, amount, currency in rows:
        programmes[pk] = (amount, currency)
        rules.append(
            FeeRule(kind='internship_application', programme_id=pk, amount=amount, currency=currency, **common)
        )
    rows = apps.get_model('internships', 'InternshipOpportunity').objects.values_list(
        'pk', 'program_id', 'application_fee_amount', 'application_fee_currency'
    )
    for pk, programme, amount, currency in rows.iterator():
        if programmes.get(programme) != (amount, currency):
            rules.append(
                FeeRule(kind='internship_application', opportunity_id=pk, amount=amount, currency=currency, **common)
            )
    rows = apps.get_model('publishing', 'Journal').objects.values_list(
        'pk', 'submission_fee', 'publication_fee_apc', 'fee_currency'
    )
    for pk, submission, publication, currency in rows:
        for kind, amount in (('paper_submission', submission), ('paper_publication', publication)):
            if amount > 0:
                rules.append(FeeRule(kind=kind, journal_id=pk, amount=amount, currency=currency, **common))
    FeeRule.objects.bulk_create(rules, batch_size=500)


def undo(apps, schema_editor):
    """The old amounts are still where they were, so only the copies go. Rules made by people stay."""
    apps.get_model('payments', 'FeeRule').objects.filter(carried_over=True).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('payments', '0002_fee_rules'),
    ]

    operations = [migrations.RunPython(carry_over, undo)]
