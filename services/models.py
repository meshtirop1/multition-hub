"""
Paid work for clients, from the first request to the last invoice.

A ``ServiceRequest`` is the centre: it names the division and the client organization, and everything else
leads back to it. Statuses change only through ``services.states.move``. Prices are copied when a client
accepts a quote, so nothing that changes later alters what someone agreed to pay.
"""

from __future__ import annotations

import secrets
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property

from divisions.visibility import DivisionRecordQuerySet

MONEY = {'max_digits': 12, 'decimal_places': 2}
MAX_MONEY = Decimal('9999999999.99')
# Words the addresses under /<division>/services/ need for themselves.
RESERVED_SLUGS = {'request', 'sent'}
OPTIONAL = '(optional)'


def _person(related_name: str = '+', **options):
    return models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name=related_name, **options
    )


def _number(prefix: str) -> str:
    return f'{prefix}-{timezone.now():%y%m}-{secrets.token_hex(4).upper()}'


def new_request_reference() -> str:
    return _number('SR')


def new_invoice_number() -> str:
    return _number('SRV-INV')


class Currency(models.TextChoices):
    USD = 'USD', 'US dollar (USD)'
    KES = 'KES', 'Kenya shilling (KES)'


# ------------------------------------------------------------------------------ what a division sells


class ServiceOfferingQuerySet(DivisionRecordQuerySet):
    def public(self):
        return self.in_public_division().filter(is_active=True)


class ServiceOffering(models.Model):
    """One service a division sells. It shows on the public site while it is active and the division is live."""

    division = models.ForeignKey('divisions.Division', on_delete=models.PROTECT, related_name='service_offerings')
    name = models.CharField(max_length=140)
    slug = models.SlugField(
        'address', max_length=80, help_text='The last part of the page address, for example image-labelling.'
    )
    summary = models.TextField(
        'short text', max_length=1200, help_text='What the client gets. Write only what is true today.'
    )
    questions = models.TextField(
        'what the client must tell us',
        blank=True,
        max_length=3000,
        help_text=(
            'One question on each line. The form always asks what the client has, how much of it and by when. '
            f'End a line with {OPTIONAL} if it may stay empty.'
        ),
    )
    reply_days = models.PositiveSmallIntegerField(
        'reply time in days',
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(60)],
        help_text='Shown to clients as a promise. Leave it empty to promise nothing.',
    )
    position = models.PositiveSmallIntegerField('order', default=0, help_text='Lower numbers come first.')
    is_active = models.BooleanField('active', default=False, help_text='Shown on the public site.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ServiceOfferingQuerySet.as_manager()

    class Meta:
        ordering = ['position', 'name', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['division', 'slug'], name='services_offering_address_once'),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        if self.slug in RESERVED_SLUGS:
            raise ValidationError({'slug': 'The site already uses this address. Choose another word.'})

    def get_absolute_url(self) -> str:
        return reverse('service_pages:offering', kwargs={'division': self.division, 'slug': self.slug})

    @property
    def reply_promise(self) -> str:
        if not self.reply_days:
            return ''
        return f'We answer within {self.reply_days} day{"" if self.reply_days == 1 else "s"}.'

    @property
    def question_list(self) -> list[tuple[str, bool]]:
        """``(question, required)`` for each line."""
        found = []
        for line in self.questions.splitlines():
            line = line.strip()
            if line:
                optional = line.lower().endswith(OPTIONAL)
                found.append((line[: -len(OPTIONAL)].strip() if optional else line, not optional))
        return found


# ------------------------------------------------------------------------------ request, quote


class ServiceRequest(models.Model):
    """What a client asked for. Its division and organization decide who sees everything that follows."""

    class Status(models.TextChoices):
        NEW = 'new', 'New'
        SCOPING = 'scoping', 'Being discussed'
        QUOTED = 'quoted', 'Quote sent'
        AGREED = 'agreed', 'Agreed'
        DECLINED = 'declined', 'Declined by Multition'
        WITHDRAWN = 'withdrawn', 'Withdrawn by the client'

    class SaysPersonalData(models.TextChoices):
        NO = 'no', 'No'
        YES = 'yes', 'Yes'
        UNSURE = 'unsure', 'I am not sure'

    OPEN = (Status.NEW, Status.SCOPING, Status.QUOTED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=20, unique=True, default=new_request_reference, editable=False)
    submission_key = models.UUIDField(
        unique=True, default=uuid.uuid4, editable=False, help_text='Set by the form, so that a double click makes one request.'
    )
    division = models.ForeignKey(
        'divisions.Division', on_delete=models.PROTECT, db_index=False, related_name='service_requests'
    )
    offering = models.ForeignKey(ServiceOffering, on_delete=models.PROTECT, related_name='requests')
    service_name = models.CharField(max_length=140, help_text='The name of the service on the day of the request.')
    organization = models.ForeignKey(
        'research.PartnerOrganization',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_index=False,
        related_name='service_requests',
        help_text='The client. Empty until the client space is opened. Never changed afterwards.',
    )
    requester = _person('service_requests')
    contact_name = models.CharField('name', max_length=150)
    contact_email = models.EmailField('email')
    organization_name = models.CharField('organization', max_length=180)
    country = models.CharField(max_length=80)
    what_they_have = models.TextField('what the client has', max_length=5000)
    how_much = models.CharField(max_length=200)
    needed_by = models.DateField(null=True, blank=True)
    answers = models.JSONField(
        default=list, blank=True, help_text='The questions of the service as they were asked, with the answers.'
    )
    says_personal_data = models.CharField(
        'client says it holds personal data', max_length=8, choices=SaysPersonalData.choices
    )

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.NEW)
    personal_data = models.BooleanField(
        null=True, blank=True, help_text='Decided by Multition. A quote cannot be sent before this is known.'
    )
    legal_note = models.TextField('legal needs', blank=True, max_length=3000, help_text='For Multition only.')
    taken_by = _person()
    taken_at = models.DateTimeField(null=True, blank=True)
    reply_due_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    close_reason = models.TextField(blank=True, max_length=2000)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'request'
        ordering = ['-created_at', 'pk']
        indexes = [
            models.Index(fields=['division', 'status', '-created_at'], name='services_request_desk_idx'),
            models.Index(fields=['organization', '-created_at'], name='services_request_client_idx'),
        ]

    def __str__(self):
        return self.reference

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN

    @property
    def is_reply_late(self) -> bool:
        return self.status == self.Status.NEW and self.reply_due_at is not None and self.reply_due_at < timezone.now()


class Quote(models.Model):
    """
    A price with milestones, terms and an end date.

    Only a draft can be edited. After that a new version is made and the old one is closed.
    """

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        REVIEW = 'review', 'Waiting for approval'
        SENT = 'sent', 'Waiting for the client'
        ACCEPTED = 'accepted', 'Accepted'
        DECLINED = 'declined', 'Declined by the client'
        EXPIRED = 'expired', 'Expired'
        REPLACED = 'replaced', 'Replaced by a newer quote'
        WITHDRAWN = 'withdrawn', 'Withdrawn by Multition'

    IN_PREPARATION = (Status.DRAFT, Status.REVIEW)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request = models.ForeignKey(ServiceRequest, on_delete=models.PROTECT, related_name='quotes')
    version = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.USD)
    total = models.DecimalField(**MONEY, default=Decimal('0.00'), help_text='The sum of the milestones.')
    terms = models.TextField(max_length=20000)
    valid_until = models.DateField(help_text='The client can accept up to and including this day.')
    payment_days = models.PositiveSmallIntegerField(
        'days to pay', default=14, validators=[MaxValueValidator(120)], help_text='Counted from the day of each invoice.'
    )
    writers = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name='+', help_text='Everybody who wrote this version. None of them can approve it.'
    )
    submitted_by = _person()
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by = _person()
    sent_at = models.DateTimeField(null=True, blank=True)
    answered_by = _person()
    closed_at = models.DateTimeField(null=True, blank=True)
    note = models.TextField(blank=True, max_length=2000, help_text='Why it was sent back, declined or withdrawn.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-version']
        indexes = [models.Index(fields=['status', 'valid_until'], name='services_quote_expiry_idx')]
        constraints = [
            models.UniqueConstraint(fields=['request', 'version'], name='services_quote_version_once'),
            models.UniqueConstraint(
                fields=['request'], condition=Q(status='sent'), name='services_quote_one_with_client'
            ),
            models.UniqueConstraint(
                fields=['request'], condition=Q(status__in=['draft', 'review']), name='services_quote_one_in_preparation'
            ),
            models.CheckConstraint(condition=Q(total__gte=0), name='services_quote_total_not_negative'),
        ]

    def __str__(self):
        return f'{self.request} quote {self.version}'

    def save(self, *args, **kwargs):
        # A second line of defence behind the service functions: what a client saw stays as it was.
        if not self._state.adding:
            _refuse_unless_draft(self.pk)
        super().save(*args, **kwargs)

    @property
    def is_past_end(self) -> bool:
        return self.valid_until < timezone.localdate()


def _refuse_unless_draft(quote_id) -> None:
    status = Quote.objects.filter(pk=quote_id).values_list('status', flat=True).first()
    if status not in (None, Quote.Status.DRAFT):
        raise ValidationError('This quote is closed. Make a new version instead.')


class QuoteMilestone(models.Model):
    """One part of a quote with its own price."""

    quote = models.ForeignKey(Quote, on_delete=models.CASCADE, related_name='milestones')
    position = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=160)
    description = models.TextField('what the client gets', max_length=3000)
    amount = models.DecimalField(**MONEY, validators=[MinValueValidator(Decimal('0.00'))])
    due_on = models.DateField('ready by', null=True, blank=True)
    change_rounds = models.PositiveSmallIntegerField(
        'rounds of changes', default=2, validators=[MaxValueValidator(20)], help_text='How often the client may ask for changes.'
    )

    class Meta:
        ordering = ['position']
        constraints = [
            models.UniqueConstraint(fields=['quote', 'position'], name='services_quote_milestone_order'),
            models.CheckConstraint(condition=Q(amount__gte=0), name='services_quote_milestone_not_negative'),
        ]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        _refuse_unless_draft(self.quote_id)
        super().save(*args, **kwargs)


# ------------------------------------------------------------------------------ the project


class Engagement(models.Model):
    """
    The project that opens when a client accepts a quote, with the price and terms as they were accepted.

    People on the team hold a role for this record, see ``services.access_rules``.
    """

    class Status(models.TextChoices):
        ACTIVE = 'active', 'In progress'
        COMPLETED = 'completed', 'Completed'
        CANCELLED = 'cancelled', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request = models.OneToOneField(ServiceRequest, on_delete=models.PROTECT, related_name='engagement')
    quote = models.OneToOneField(Quote, on_delete=models.PROTECT, related_name='engagement')
    name = models.CharField(max_length=170)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    currency = models.CharField(max_length=3, choices=Currency.choices)
    total = models.DecimalField(**MONEY)
    terms = models.TextField()
    payment_days = models.PositiveSmallIntegerField()
    personal_data = models.BooleanField(help_text='No file can be uploaded before a signed data agreement is recorded.')
    accepted_by = _person('accepted_engagements')
    accepted_name = models.CharField(max_length=150, help_text='The name the client typed when accepting.')
    accepted_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)
    close_reason = models.TextField(blank=True, max_length=2000)

    class Meta:
        verbose_name = 'project'
        ordering = ['-accepted_at', 'pk']

    def __str__(self):
        return self.name


class Milestone(models.Model):
    """A part of the project the client accepts and pays for. The amount never changes."""

    class Status(models.TextChoices):
        PLANNED = 'planned', 'In progress'
        DELIVERED = 'delivered', 'Waiting for the client'
        CHANGES = 'changes', 'Changes asked for'
        ACCEPTED = 'accepted', 'Accepted'
        CANCELLED = 'cancelled', 'Cancelled'

    engagement = models.ForeignKey(Engagement, on_delete=models.PROTECT, related_name='milestones')
    position = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=160)
    description = models.TextField()
    amount = models.DecimalField(**MONEY)
    due_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PLANNED)
    change_rounds = models.PositiveSmallIntegerField(help_text='Agreed rounds, plus any that Multition added.')
    rounds_used = models.PositiveSmallIntegerField(default=0)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['position']
        constraints = [
            models.UniqueConstraint(fields=['engagement', 'position'], name='services_milestone_order'),
            models.CheckConstraint(
                condition=Q(rounds_used__lte=models.F('change_rounds')), name='services_milestone_rounds_within_limit'
            ),
        ]

    def __str__(self):
        return self.title

    @property
    def rounds_left(self) -> int:
        return self.change_rounds - self.rounds_used


class Deliverable(models.Model):
    """One delivery of a milestone, and what the client answered. Each round of changes adds another."""

    class Answer(models.TextChoices):
        WAITING = 'waiting', 'Waiting for the client'
        ACCEPTED = 'accepted', 'Accepted'
        CHANGES = 'changes', 'Changes asked for'

    milestone = models.ForeignKey(Milestone, on_delete=models.PROTECT, related_name='deliverables')
    number = models.PositiveSmallIntegerField()
    note = models.TextField('what was delivered', max_length=5000)
    delivered_by = _person()
    delivered_at = models.DateTimeField(default=timezone.now)
    answer = models.CharField(max_length=10, choices=Answer.choices, default=Answer.WAITING)
    answer_note = models.TextField(blank=True, max_length=5000)
    answered_by = _person()
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'delivery'
        verbose_name_plural = 'deliveries'
        ordering = ['-number']
        constraints = [
            models.UniqueConstraint(fields=['milestone', 'number'], name='services_deliverable_number_once'),
        ]

    def __str__(self):
        return f'{self.milestone}, delivery {self.number}'


class DataAgreement(models.Model):
    """The record of a signed agreement about personal data. The signed paper itself is kept elsewhere."""

    engagement = models.ForeignKey(Engagement, on_delete=models.PROTECT, related_name='data_agreements')
    reference = models.CharField(max_length=120, help_text='Number or place of the signed document.')
    signed_on = models.DateField()
    signed_for_client = models.CharField('signed for the client by', max_length=150)
    signed_for_multition = models.CharField('signed for Multition by', max_length=150)
    ends_on = models.DateField('last day', null=True, blank=True, help_text='Leave it empty if it has no end date.')
    recorded_by = _person()
    recorded_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = _person()

    class Meta:
        ordering = ['-recorded_at', '-pk']

    def __str__(self):
        return self.reference

    @property
    def is_valid(self) -> bool:
        today = timezone.localdate()
        return self.ended_at is None and self.signed_on <= today and (self.ends_on is None or self.ends_on >= today)


# ------------------------------------------------------------------------------ the client space


class Message(models.Model):
    """One message between the client and Multition. Both sides see all of them."""

    request = models.ForeignKey(ServiceRequest, on_delete=models.PROTECT, db_index=False, related_name='messages')
    author = _person()
    from_client = models.BooleanField()
    body = models.TextField(max_length=8000)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [models.Index(fields=['request', '-created_at'], name='services_message_idx')]

    def __str__(self):
        return f'{self.request} message'


def project_file_path(instance, _filename) -> str:
    """A folder for each client. The stored name says nothing about the content."""
    organization = instance.engagement.request.organization_id
    return f'client_files/{organization}/{instance.engagement_id}/{secrets.token_hex(16)}.enc'


class ProjectFile(models.Model):
    """A file in the client space. It is stored encrypted and opens only after a malware check."""

    class Check(models.TextChoices):
        WAITING = 'waiting', 'Being checked for malware'
        CLEAN = 'clean', 'Checked'
        REFUSED = 'refused', 'Refused: malware found'
        SKIPPED = 'skipped', 'Not checked (development only)'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    engagement = models.ForeignKey(Engagement, on_delete=models.PROTECT, db_index=False, related_name='files')
    deliverable = models.ForeignKey(
        Deliverable, on_delete=models.PROTECT, null=True, blank=True, related_name='files'
    )
    name = models.CharField(max_length=180)
    note = models.CharField(max_length=300, blank=True)
    content_type = models.CharField(max_length=120)
    size = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    stored = models.FileField(upload_to=project_file_path, max_length=250, blank=True)
    from_client = models.BooleanField()
    uploaded_by = _person()
    uploaded_at = models.DateTimeField(default=timezone.now)
    check_status = models.CharField(max_length=10, choices=Check.choices, default=Check.WAITING)
    checked_at = models.DateTimeField(null=True, blank=True)
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = _person()

    class Meta:
        ordering = ['-uploaded_at', '-pk']
        indexes = [
            models.Index(fields=['engagement', '-uploaded_at'], name='services_file_idx'),
            models.Index(
                fields=['uploaded_at'],
                condition=Q(check_status='waiting', removed_at__isnull=True),
                name='services_file_waiting_idx',
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def can_be_opened(self) -> bool:
        return self.removed_at is None and self.check_status in (self.Check.CLEAN, self.Check.SKIPPED)


# ------------------------------------------------------------------------------ money


class ServiceInvoice(models.Model):
    """The bill for one accepted milestone. Paid through the shared payments code."""

    class Status(models.TextChoices):
        ISSUED = 'issued', 'Waiting for payment'
        PAID = 'paid', 'Paid'
        WAIVED = 'waived', 'Nothing to pay'
        REFUNDED = 'refunded', 'Refunded'
        VOID = 'void', 'Cancelled'

    class Method(models.TextChoices):
        PAYSTACK = 'paystack', 'Paystack'
        SANDBOX = 'sandbox', 'Paystack (sandbox)'
        BANK = 'bank', 'Bank transfer'

    REISSUABLE = (Status.VOID, Status.REFUNDED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    number = models.CharField(max_length=30, unique=True, default=new_invoice_number, editable=False)
    engagement = models.ForeignKey(Engagement, on_delete=models.PROTECT, related_name='invoices')
    milestone = models.ForeignKey(Milestone, on_delete=models.PROTECT, related_name='invoices')
    billed_to = models.CharField(max_length=180, help_text='The name of the client on the day of the invoice.')
    currency = models.CharField(max_length=3, choices=Currency.choices)
    total = models.DecimalField(**MONEY, help_text='The sum of the lines.')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ISSUED)
    issued_at = models.DateTimeField(default=timezone.now)
    due_on = models.DateField()
    paid_at = models.DateTimeField(null=True, blank=True)
    payment_method = models.CharField(max_length=10, choices=Method.choices, blank=True)
    payment_reference = models.CharField(max_length=80, blank=True)
    paid_amount = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True,
        help_text='What was charged, in the currency it was charged in.',
    )
    paid_currency = models.CharField(max_length=3, blank=True)
    exchange_rate = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True)
    settled_by = _person()
    note = models.CharField(max_length=500, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'invoice'
        ordering = ['-issued_at', 'pk']
        indexes = [models.Index(fields=['status', '-issued_at'], name='services_invoice_status_idx')]
        constraints = [
            models.UniqueConstraint(
                fields=['milestone'],
                condition=~Q(status__in=['void', 'refunded']),
                name='services_invoice_once_per_milestone',
            ),
            models.UniqueConstraint(
                Lower('payment_reference'),
                condition=Q(payment_method='bank') & ~Q(payment_reference=''),
                name='services_invoice_bank_reference_once',
            ),
            models.CheckConstraint(condition=Q(total__gte=0), name='services_invoice_total_not_negative'),
        ]

    def __str__(self):
        return self.number

    @property
    def is_payable(self) -> bool:
        return self.status == self.Status.ISSUED and self.total > 0

    @cached_property
    def has_unmatched_payment(self) -> bool:
        """Money arrived that does not match this open invoice, so nobody may be asked to pay again."""
        return self.is_payable and self.checkouts.filter(unmatched_minor__isnull=False).exists()

    @property
    def is_overdue(self) -> bool:
        return self.status == self.Status.ISSUED and self.due_on < timezone.localdate()


class ServiceInvoiceLine(models.Model):
    """One line of a bill. A discount is a line below zero."""

    class Kind(models.TextChoices):
        MILESTONE = 'milestone', 'Milestone'
        DISCOUNT = 'discount', 'Discount'

    invoice = models.ForeignKey(ServiceInvoice, on_delete=models.CASCADE, related_name='lines')
    kind = models.CharField(max_length=10, choices=Kind.choices)
    description = models.CharField(max_length=300)
    amount = models.DecimalField(**MONEY)

    class Meta:
        ordering = ['pk']

    def __str__(self):
        return self.description


class ServiceCheckout(models.Model):
    """
    One attempt to pay an invoice online.

    Every reference is kept, so a payment made in an older browser tab still finds its invoice.
    """

    invoice = models.ForeignKey(ServiceInvoice, on_delete=models.CASCADE, related_name='checkouts')
    reference = models.CharField(max_length=80, unique=True)
    amount = models.DecimalField(**MONEY)
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    answered_at = models.DateTimeField(
        null=True, blank=True, help_text='When Paystack said that this was paid. Until then we keep asking for a day.',
    )
    unmatched_minor = models.PositiveBigIntegerField(
        null=True, blank=True,
        help_text='What arrived, in cents, when the payment did not match the invoice. Empty again once it is refunded.',
    )

    class Meta:
        ordering = ['-started_at']

    def __str__(self):
        return self.reference
