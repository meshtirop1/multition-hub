"""Fee rules, payments that need a person, discount codes and every use of a code."""

from __future__ import annotations

import re
import secrets
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

CODE_PATTERN = re.compile(r'^[A-Z0-9-]{4,32}$')
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # no 0/O or 1/I, which are easy to misread


def normalize_code(raw: str) -> str:
    """Codes are case-insensitive and ignore spaces: ' imkhgy ' and 'IMKHGY' are the same code."""
    return re.sub(r'\s+', '', raw or '').upper()


def generate_code(length: int = 8) -> str:
    return ''.join(secrets.choice(CODE_ALPHABET) for _ in range(length))


class FeeRuleQuerySet(models.QuerySet):
    def in_force(self, at=None):
        """The approved rules that count at ``at`` (now by default)."""
        at = at or timezone.now()
        return self.filter(status=FeeRule.Status.APPROVED, starts_at__lte=at).filter(
            Q(ends_at__isnull=True) | Q(ends_at__gt=at)
        )

    def delete(self):
        raise ValidationError('Fee rules are kept for the payment record. Close the rule instead.')


class FeeRule(models.Model):
    """
    What one fee costs from a given moment. One person proposes a rule, another person approves it.

    A rule never changes after that. It can only be closed, by hand or because an approved rule replaces it.
    The rules are used through ``payments.fees`` and changed through ``payments.fee_rules``.
    """

    class Kind(models.TextChoices):
        INTERNSHIP_APPLICATION = 'internship_application', 'Internship application'
        PAPER_SUBMISSION = 'paper_submission', 'Paper submission'
        PAPER_PUBLICATION = 'paper_publication', 'Paper publication'

    class Status(models.TextChoices):
        PROPOSED = 'proposed', 'Waiting for approval'
        APPROVED = 'approved', 'Approved'
        DECLINED = 'declined', 'Declined'

    kind = models.CharField(max_length=32, choices=Kind.choices)
    programme = models.ForeignKey(
        'internships.InternshipProgram', on_delete=models.PROTECT, null=True, blank=True, related_name='fee_rules'
    )
    opportunity = models.ForeignKey(
        'internships.InternshipOpportunity', on_delete=models.PROTECT, null=True, blank=True, related_name='fee_rules'
    )
    journal = models.ForeignKey(
        'publishing.Journal', on_delete=models.PROTECT, null=True, blank=True, related_name='fee_rules'
    )
    amount = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0.00'))], help_text='0 makes the fee free.'
    )
    currency = models.CharField(max_length=8, default='USD')
    starts_at = models.DateTimeField(default=timezone.now)
    ends_at = models.DateTimeField(null=True, blank=True, help_text='Empty while no end is known.')
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PROPOSED)
    note = models.TextField(blank=True, help_text='Why the amount is right. Staff only.')
    carried_over = models.BooleanField(
        default=False, editable=False, help_text='Copied from the amounts in use when fee rules were introduced.'
    )
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = FeeRuleQuerySet.as_manager()

    # Field that says what the rule is for -> the kinds of fee it can be used with.
    TARGETS = {
        'programme': {Kind.INTERNSHIP_APPLICATION},
        'opportunity': {Kind.INTERNSHIP_APPLICATION},
        'journal': {Kind.PAPER_SUBMISSION, Kind.PAPER_PUBLICATION},
    }
    # What may still change, by the status the rule has in the database.
    CHANGEABLE = {
        Status.PROPOSED: {'status', 'starts_at', 'decided_by_id', 'decided_at'},
        Status.APPROVED: {'ends_at', 'closed_by_id', 'closed_at'},
        Status.DECLINED: set(),
    }

    class Meta:
        ordering = ['-starts_at', '-pk']
        indexes = [
            models.Index(fields=['programme', 'status', 'starts_at'], name='pay_rule_programme_idx'),
            models.Index(fields=['opportunity', 'status', 'starts_at'], name='pay_rule_position_idx'),
            models.Index(fields=['journal', 'kind', 'status', 'starts_at'], name='pay_rule_journal_idx'),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gte=0), name='pay_rule_amount_not_negative'),
            models.CheckConstraint(
                condition=Q(ends_at__isnull=True) | Q(ends_at__gte=F('starts_at')), name='pay_rule_ends_after_start'
            ),
            models.CheckConstraint(
                condition=Q(
                    kind='internship_application', programme__isnull=False, opportunity__isnull=True, journal__isnull=True
                )
                | Q(kind='internship_application', programme__isnull=True, opportunity__isnull=False, journal__isnull=True)
                | Q(
                    kind__in=['paper_submission', 'paper_publication'],
                    programme__isnull=True,
                    opportunity__isnull=True,
                    journal__isnull=False,
                ),
                name='pay_rule_one_matching_target',
            ),
            models.CheckConstraint(
                condition=Q(proposed_by__isnull=True) | Q(decided_by__isnull=True) | ~Q(proposed_by=F('decided_by')),
                name='pay_rule_two_people',
            ),
            models.UniqueConstraint(
                fields=['programme'], condition=Q(status='approved', ends_at__isnull=True), name='pay_rule_one_open_programme'
            ),
            models.UniqueConstraint(
                fields=['opportunity'], condition=Q(status='approved', ends_at__isnull=True), name='pay_rule_one_open_position'
            ),
            models.UniqueConstraint(
                fields=['journal', 'kind'], condition=Q(status='approved', ends_at__isnull=True), name='pay_rule_one_open_journal'
            ),
        ]

    def __str__(self):
        return f'{self.get_kind_display()}: {self.currency} {self.amount} ({self.target})'


    @property
    def target(self):
        return self.opportunity or self.programme or self.journal

    @property
    def is_in_force(self) -> bool:
        now = timezone.now()
        return self.status == self.Status.APPROVED and self.starts_at <= now and (not self.ends_at or self.ends_at > now)

    @property
    def state_label(self) -> str:
        if self.status != self.Status.APPROVED:
            return self.get_status_display()
        if self.is_in_force:
            return 'In use'
        return 'Closed' if self.is_over else 'Starts later'

    @property
    def is_over(self) -> bool:
        """It counts no more, or it was closed before it started and never will."""
        return bool(self.ends_at and self.ends_at <= max(self.starts_at, timezone.now()))

    def save(self, *args, **kwargs):
        if not self._state.adding:
            # Asked fresh, so that a rule read before it was closed cannot open it again.
            stored = type(self)._base_manager.filter(pk=self.pk).values(
                *(field.attname for field in self._meta.concrete_fields)
            ).get()
            may_change = self.CHANGEABLE.get(stored.get('status'), set())
            changed = {name for name, value in stored.items() if getattr(self, name) != value}
            if changed - may_change:
                raise ValidationError('A fee rule is never edited. Close it and propose a new one.')
            old_end, new_end = stored.get('ends_at'), self.ends_at
            if 'ends_at' in changed and old_end and (new_end is None or new_end > old_end):
                raise ValidationError('A fee rule cannot be made longer. Propose a new one.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Fee rules are kept for the payment record. Close the rule instead.')


class PaymentIssue(models.Model):
    """Money that the code will not settle alone. Finance looks at it, acts, and writes down what was done."""

    class Kind(models.TextChoices):
        DUPLICATE = 'duplicate', 'Paid twice'
        LATE = 'late', 'Paid after the fee was closed'
        MISMATCH = 'mismatch', 'Wrong amount or currency'
        OVERPAID = 'overpaid', 'Paid too much'
        PARTLY_REFUNDED = 'partly_refunded', 'Only part was refunded'
        REFUND_FIRST = 'refund_first', 'Refund without a recorded payment'
        REFUND_DUE = 'refund_due', 'Refund due'

    flow = models.CharField(max_length=20)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    record = models.CharField(max_length=48, help_text='The invoice or application number.')
    reference = models.CharField(max_length=140, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=8, blank=True)
    detail = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True, db_index=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    resolution = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            # A webhook that is sent again finds the first record.
            models.UniqueConstraint(fields=['flow', 'kind', 'record', 'reference'], name='pay_issue_once'),
        ]

    def __str__(self):
        return f'{self.get_kind_display()}: {self.record}'


class PaymentRefund(models.Model):
    """One refund that Paystack finished. Several parts can add up to the whole payment."""

    event_id = models.CharField(max_length=300, unique=True, help_text='A message that is sent again finds this row.')
    reference = models.CharField(max_length=140, db_index=True, help_text='The payment that was refunded.')
    amount_minor = models.PositiveBigIntegerField(null=True, blank=True, help_text='Empty: all of it.')
    currency = models.CharField(max_length=8, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-received_at', '-pk']

    def __str__(self):
        return f'Refund of {self.reference}'


class PaymentCheckout(models.Model):
    """One online checkout attempt. Kept so a second attempt never hides the first from reconciliation or return."""

    flow = models.CharField(max_length=20)
    record = models.CharField(max_length=48, help_text='The invoice or application number.')
    reference = models.CharField(max_length=140, unique=True)
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    answered_at = models.DateTimeField(
        null=True, blank=True, help_text='When Paystack said that this was paid. Until then we keep asking for a day.',
    )

    class Meta:
        ordering = ['-started_at', '-pk']
        indexes = [
            models.Index(fields=['flow', 'record'], name='pay_checkout_record_idx'),
        ]

    def __str__(self):
        return f'{self.flow}:{self.record} ({self.reference})'

    @classmethod
    def record_attempt(cls, *, flow: str, record: str, reference: str) -> None:
        if reference:
            cls.objects.get_or_create(
                reference=reference[:140],
                defaults={'flow': flow[:20], 'record': record[:48]},
            )

    @classmethod
    def record_for(cls, *, flow: str, reference: str) -> str:
        if not reference:
            return ''
        return cls.objects.filter(flow=flow, reference=reference).values_list('record', flat=True).first() or ''

    @classmethod
    def matches(cls, *, flow: str, records, reference: str) -> bool:
        if not reference:
            return False
        names = [records] if isinstance(records, str) else list(records)
        return bool(names) and cls.objects.filter(flow=flow, record__in=names, reference=reference).exists()


class DiscountCode(models.Model):
    """A code a payer enters at checkout to get a percentage off a fee (100% makes it free)."""

    class AppliesTo(models.TextChoices):
        ANY = 'any', 'Any fee'
        INTERNSHIP_APPLICATION = 'internship_application', 'Internship application fee'
        RESEARCH_ABSTRACT = 'research_abstract', 'Research abstract submission fee'
        RESEARCH_PUBLICATION = 'research_publication', 'Research publication fee'
        PUBLISHING_INVOICE = 'publishing_invoice', 'Journal fee invoice'
        PARTNER_INVOICE = 'partner_invoice', 'Partner / customer invoice'
        SERVICE_INVOICE = 'service_invoice', 'Invoice for a service'

    code = models.CharField(
        max_length=32,
        unique=True,
        blank=True,
        help_text='4-32 letters, digits or dashes, e.g. IMKHGY. Not case-sensitive. Leave empty to generate one.',
    )
    description = models.CharField(max_length=200, blank=True, help_text='Internal note: who the code is for.')
    percent_off = models.PositiveSmallIntegerField(
        default=100,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text='100 makes the fee free. Anything lower reduces the amount charged through Paystack.',
    )
    applies_to = models.CharField(max_length=32, choices=AppliesTo.choices, default=AppliesTo.ANY)
    internship_opportunity = models.ForeignKey(
        'internships.InternshipOpportunity',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='discount_codes',
        help_text='Optional: only valid for this internship.',
    )
    research_call = models.ForeignKey(
        'research.ResearchCall',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='discount_codes',
        help_text='Optional: only valid for submissions to this research call.',
    )
    journal = models.ForeignKey(
        'publishing.Journal',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='discount_codes',
        help_text='Optional: only valid for invoices of this journal.',
    )
    client_deployment = models.ForeignKey(
        'deployments.ClientDeployment',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='discount_codes',
        help_text='Optional: only valid for invoices of this partner deployment.',
    )
    max_uses = models.PositiveIntegerField(null=True, blank=True, help_text='Leave empty for unlimited uses.')
    times_used = models.PositiveIntegerField(default=0, editable=False)
    one_use_per_person = models.BooleanField(default=True, help_text='The same person (account or email) can use it once.')
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True, help_text='Leave empty for no expiry.')
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Restriction field -> the fee types it can be combined with.
    RESTRICTION_SCOPES = {
        'internship_opportunity': {AppliesTo.INTERNSHIP_APPLICATION},
        'research_call': {AppliesTo.RESEARCH_ABSTRACT, AppliesTo.RESEARCH_PUBLICATION},
        'journal': {AppliesTo.PUBLISHING_INVOICE},
        'client_deployment': {AppliesTo.PARTNER_INVOICE},
    }

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'discount code'

    def __str__(self):
        return f'{self.code} ({self.percent_off}% off)'

    @property
    def is_free(self) -> bool:
        return self.percent_off >= 100

    @property
    def uses_left(self) -> int | None:
        return None if self.max_uses is None else max(self.max_uses - self.times_used, 0)

    def restrictions(self) -> dict[str, int]:
        return {name: getattr(self, f'{name}_id') for name in self.RESTRICTION_SCOPES if getattr(self, f'{name}_id')}

    def clean(self):
        self.code = normalize_code(self.code)
        if self.code and not CODE_PATTERN.match(self.code):
            raise ValidationError({'code': 'Use 4-32 letters, digits or dashes.'})
        restricted = self.restrictions()
        if len(restricted) > 1:
            raise ValidationError('Limit a code to one internship, research call, journal or deployment, not several.')
        for name in restricted:
            allowed = self.RESTRICTION_SCOPES[name]
            if self.applies_to != self.AppliesTo.ANY and self.applies_to not in allowed:
                raise ValidationError({name: f'This does not match "{self.get_applies_to_display()}".'})
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValidationError({'valid_until': 'The expiry must be after the start.'})

    def save(self, *args, **kwargs):
        self.code = normalize_code(self.code)
        if not self.code:
            self.code = generate_code()
            while DiscountCode.objects.filter(code=self.code).exists():
                self.code = generate_code()
        super().save(*args, **kwargs)


class DiscountRedemption(models.Model):
    """One use of a code on one fee. A fee can carry at most one code."""

    code = models.ForeignKey(DiscountCode, on_delete=models.PROTECT, related_name='redemptions')
    applies_to = models.CharField(max_length=32, choices=DiscountCode.AppliesTo.choices)
    target_key = models.CharField(max_length=140, unique=True, help_text='The fee the code was used on.')
    target_label = models.CharField(max_length=240, blank=True)
    payer_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='discount_redemptions',
    )
    payer_email = models.EmailField(blank=True)
    percent_off = models.PositiveSmallIntegerField()
    original_amount = models.DecimalField(max_digits=14, decimal_places=2)
    discount_amount = models.DecimalField(max_digits=14, decimal_places=2)
    final_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    currency = models.CharField(max_length=8, default='USD')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.code.code} on {self.target_label or self.target_key}'
