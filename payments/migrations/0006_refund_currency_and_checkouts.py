import django.utils.timezone
from django.db import migrations, models

BATCH_SIZE = 400
EVENT_ISSUE_KINDS = ('partly_refunded', 'refund_first', 'overpaid', 'duplicate', 'late', 'mismatch')


def _add_currency(known: dict[str, set[str]], reference: str, currency: str) -> None:
    code = (currency or '').strip().upper()[:8]
    if reference and code:
        known.setdefault(reference, set()).add(code)


def _batches(values: list[str]):
    for start in range(0, len(values), BATCH_SIZE):
        yield values[start:start + BATCH_SIZE]


def fill_refund_currency(apps, schema_editor):
    """Fill PaymentRefund.currency only where existing payment records state the exact charged currency."""
    PaymentRefund = apps.get_model('payments', 'PaymentRefund')
    refs = list(PaymentRefund.objects.filter(currency='').values_list('reference', flat=True).distinct())
    if not refs:
        return

    known: dict[str, set[str]] = {}
    PaymentIssue = apps.get_model('payments', 'PaymentIssue')
    InternshipApplication = apps.get_model('internships', 'InternshipApplication')
    PublishingFeeInvoice = apps.get_model('publishing', 'PublishingFeeInvoice')
    ServiceInvoice = apps.get_model('services', 'ServiceInvoice')

    for batch in _batches(refs):
        for ref, currency in (
            PaymentIssue.objects.filter(reference__in=batch, kind__in=EVENT_ISSUE_KINDS)
            .exclude(currency='')
            .values_list('reference', 'currency')
        ):
            _add_currency(known, ref, currency)
        for pay_ref, ps_ref, currency in (
            InternshipApplication.objects.filter(
                models.Q(payment_reference__in=batch) | models.Q(paystack_reference__in=batch)
            )
            .exclude(paid_currency='')
            .values_list('payment_reference', 'paystack_reference', 'paid_currency')
        ):
            _add_currency(known, pay_ref or ps_ref, currency)
        for paid_ref, ps_ref, currency in (
            PublishingFeeInvoice.objects.filter(
                models.Q(external_reference__in=batch) | models.Q(paystack_reference__in=batch)
            )
            .exclude(paid_currency='')
            .values_list('external_reference', 'paystack_reference', 'paid_currency')
        ):
            _add_currency(known, paid_ref or ps_ref, currency)
        for ref, currency in (
            ServiceInvoice.objects.filter(payment_reference__in=batch)
            .exclude(paid_currency='')
            .values_list('payment_reference', 'paid_currency')
        ):
            _add_currency(known, ref, currency)

    by_currency: dict[str, list[str]] = {}
    for ref, currencies in known.items():
        if len(currencies) == 1:
            by_currency.setdefault(next(iter(currencies)), []).append(ref)
    for currency, matched_refs in by_currency.items():
        for batch in _batches(matched_refs):
            PaymentRefund.objects.filter(currency='', reference__in=batch).update(currency=currency)


class Migration(migrations.Migration):

    dependencies = [
        ('internships', '0008_application_fees'),
        ('payments', '0005_payment_refunds'),
        ('publishing', '0014_paper_fees'),
        ('services', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='paymentrefund',
            name='currency',
            field=models.CharField(blank=True, max_length=8),
        ),
        migrations.CreateModel(
            name='PaymentCheckout',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('flow', models.CharField(max_length=20)),
                ('record', models.CharField(help_text='The invoice or application number.', max_length=48)),
                ('reference', models.CharField(max_length=140, unique=True)),
                ('started_at', models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
            ],
            options={
                'ordering': ['-started_at', '-pk'],
                'indexes': [models.Index(fields=['flow', 'record'], name='pay_checkout_record_idx')],
            },
        ),
        migrations.RunPython(fill_refund_currency, migrations.RunPython.noop),
    ]
