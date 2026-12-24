"""Plain-text payment receipts shared by every paid flow (research, publishing, internships, deployments)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from django.conf import settings
from django.utils import timezone


@dataclass
class Receipt:
    description: str
    reference: str
    amount: Decimal
    currency: str
    paid_at: datetime | None = None
    method: str = 'Paystack'
    payer_name: str = ''
    extra_lines: tuple[str, ...] = ()

    @property
    def subject(self) -> str:
        return f'Payment receipt {self.reference}'

    def as_text(self) -> str:
        site = getattr(settings, 'MULTITION_SITE', {})
        paid_at = timezone.localtime(self.paid_at or timezone.now())
        lines = [
            f'Dear {self.payer_name},' if self.payer_name else 'Hello,',
            '',
            'Thank you. We have received your payment. Please keep this receipt for your records.',
            '',
            'PAYMENT RECEIPT',
            f'Description : {self.description}',
            f'Reference   : {self.reference}',
            f'Amount      : {self.currency} {Decimal(self.amount):,.2f}',
            f'Paid on     : {paid_at:%d %b %Y %H:%M} ({timezone.get_current_timezone_name()})',
            f'Paid via    : {self.method}',
            'Status      : Paid',
            *self.extra_lines,
            '',
            f'{site.get("COMPANY_NAME", "Multition Health Tech")} | {site.get("LOCATION", "Nairobi, Kenya")}',
            f'Questions about this payment: {site.get("CONTACT_EMAIL", "")}',
            'This receipt was generated automatically after the payment was confirmed.',
        ]
        return '\n'.join(lines)
