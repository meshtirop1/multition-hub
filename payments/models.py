"""Discount codes: staff-issued codes that make a fee free or cheaper, and a record of every use."""

from __future__ import annotations

import re
import secrets
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

CODE_PATTERN = re.compile(r'^[A-Z0-9-]{4,32}$')
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # no 0/O or 1/I, which are easy to misread


def normalize_code(raw: str) -> str:
    """Codes are case-insensitive and ignore spaces: ' imkhgy ' and 'IMKHGY' are the same code."""
    return re.sub(r'\s+', '', raw or '').upper()


def generate_code(length: int = 8) -> str:
    return ''.join(secrets.choice(CODE_ALPHABET) for _ in range(length))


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
