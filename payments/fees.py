"""
What a fee costs right now.

An approved rule in force decides. Without one, an internship position keeps the amount written on the
position itself, and a journal charges nothing by itself. See docs/FEES.md.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Q

from payments.models import FeeRule


@dataclass(frozen=True)
class FeeQuote:
    """An amount to charge, and the rule it comes from. ``rule`` is None for the amount on the position."""

    amount: Decimal
    currency: str
    rule: FeeRule | None = None

    @property
    def is_free(self) -> bool:
        return self.amount <= 0

    def __str__(self):
        return 'no fee' if self.is_free else f'{self.currency} {self.amount:.2f}'


@dataclass(frozen=True)
class JournalFees:
    """The fees of a journal. None means that no rule is in force, so nothing is charged automatically."""

    submission: FeeQuote | None = None
    publication: FeeQuote | None = None

    def __bool__(self):
        return bool(self.submission or self.publication)


def _quote(rule: FeeRule) -> FeeQuote:
    return FeeQuote(rule.amount, rule.currency, rule)


def attach_position_fees(positions: Iterable, at=None) -> list:
    """Set ``position.fee`` for many positions with one query. Returns them as a list."""
    positions = list(positions)
    rules = FeeRule.objects.in_force(at).filter(
        Q(opportunity__in=[position.pk for position in positions])
        | Q(programme__in={position.program_id for position in positions if position.program_id})
    )
    by_position, by_programme = {}, {}
    # Oldest first, so that the newest rule wins if two ever overlap.
    for rule in rules.order_by('starts_at', 'pk') if positions else ():
        if rule.opportunity_id:
            by_position[rule.opportunity_id] = rule
        else:
            by_programme[rule.programme_id] = rule
    for position in positions:
        rule = by_position.get(position.pk) or by_programme.get(position.program_id)
        position.fee = (
            _quote(rule) if rule else FeeQuote(position.application_fee_amount, position.application_fee_currency)
        )
    return positions


def position_fee(position, at=None) -> FeeQuote:
    """The fee for sending an application for this position. Always read fresh."""
    return attach_position_fees([position], at)[0].fee


def attach_journal_fees(journals: Iterable, at=None) -> list:
    """Set ``journal.fees`` for many journals with one query. Returns them as a list."""
    journals = list(journals)
    found = {}
    if journals:
        rules = FeeRule.objects.in_force(at).filter(journal__in=[journal.pk for journal in journals])
        for rule in rules.order_by('starts_at', 'pk'):
            found[rule.journal_id, rule.kind] = _quote(rule)
    for journal in journals:
        journal.fees = JournalFees(
            found.get((journal.pk, FeeRule.Kind.PAPER_SUBMISSION)), found.get((journal.pk, FeeRule.Kind.PAPER_PUBLICATION))
        )
    return journals


def journal_fees(journal, at=None) -> JournalFees:
    """The fees of a journal. Always read fresh."""
    return attach_journal_fees([journal], at)[0].fees


def open_position_fees() -> list[str]:
    """The different fees of the positions people can apply for today, for example ['USD 10.00']."""
    from internships.division_modules import open_positions

    positions = attach_position_fees(
        open_positions().only('pk', 'program', 'application_fee_amount', 'application_fee_currency')
    )
    quotes = {(position.fee.currency, position.fee.amount.quantize(Decimal('0.01'))) for position in positions}
    return [str(FeeQuote(amount, currency)) for currency, amount in sorted(quotes)]
