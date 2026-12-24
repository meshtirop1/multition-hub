"""
Propose, approve, decline and close fee rules.

Two different people are needed for every rule, and being a superuser does not change that. A person is
recognised by account and by email address, because one person may have an account in several portals.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.access import allowed, can
from accounts.audit import log_audit_event
from payments import paystack
from payments.models import FeeRule

PROPOSE_FEES = 'payments.propose_fees'
FINANCE = 'can_access_finance'


def is_finance(person) -> bool:
    return bool(person and person.is_authenticated and person.has_workspace_permission(FINANCE))


def same_person(one, other) -> bool:
    if one is None or other is None:
        return False
    return one.pk == other.pk or bool(one.email and one.email.lower() == other.email.lower())


def may_propose(person, target) -> bool:
    """Finance proposes everywhere, a division manager for the journals and programmes of the division."""
    if is_finance(person):
        return True
    place = getattr(target, 'program', target)  # A position belongs to its programme.
    return place is not None and can(person, PROPOSE_FEES, place)


def visible_rules(person):
    """Finance sees every rule, a division manager those of the division."""
    from internships.models import InternshipProgram
    from publishing.models import Journal

    rules = FeeRule.objects.select_related('programme', 'opportunity', 'journal', 'proposed_by', 'decided_by', 'closed_by')
    if is_finance(person):
        return rules
    programmes = allowed(person, PROPOSE_FEES, InternshipProgram.objects.all()).values('pk')
    journals = allowed(person, PROPOSE_FEES, Journal.objects.all()).values('pk')
    return (
        rules.filter(programme__in=programmes)
        | rules.filter(opportunity__program__in=programmes)
        | rules.filter(journal__in=journals)
    )


def _audit(action: str, rule: FeeRule, person, request, **extra) -> None:
    log_audit_event(
        action=f'payments.fee_rule.{action}',
        resource_type='fee_rule',
        resource_id=str(rule.pk),
        actor=person,
        request=request,
        metadata={
            'kind': rule.kind,
            'target': str(rule.target),
            'amount': str(rule.amount),
            'currency': rule.currency,
            'starts_at': rule.starts_at.isoformat(),
            **extra,
        },
    )


def check_currency(currency: str) -> str:
    currency = (currency or '').strip().upper()
    if not re.fullmatch('[A-Z]{3}', currency):
        raise ValidationError({'currency': 'Write the currency as three letters, for example USD.'})
    charged_in = paystack.charge_currency()
    if charged_in and paystack.fx_rate(currency, charged_in) is None:
        raise ValidationError({'currency': f'This site has no exchange rate from {currency} to {charged_in}.'})
    return currency


def propose(
    person, *, kind: str, target, amount: Decimal, currency: str, starts_at: datetime | None = None,
    ends_at: datetime | None = None, note: str = '', request=None,
) -> FeeRule:
    """Write down a new amount for one programme, position or journal. It counts only after approval."""
    from internships.models import InternshipOpportunity, InternshipProgram

    if not may_propose(person, target):
        raise PermissionDenied('You cannot propose a fee here.')
    field = {InternshipProgram: 'programme', InternshipOpportunity: 'opportunity'}.get(type(target), 'journal')
    starts_at = starts_at or timezone.now()
    if ends_at and ends_at <= max(starts_at, timezone.now()):
        raise ValidationError({'ends_at': 'The end must be in the future and after the start.'})
    rule = FeeRule(
        kind=kind, amount=amount, currency=check_currency(currency), starts_at=starts_at, ends_at=ends_at,
        note=note.strip(), proposed_by=person, **{field: target},
    )
    rule.full_clean()
    if field != 'journal' and rule.amount >= 1_000_000:
        raise ValidationError({'amount': 'The highest application fee is 999999.99.'})
    rule.save()
    _audit('proposed', rule, person, request)
    return rule


def _lock(rule: FeeRule) -> FeeRule:
    """Lock what the rule is for first, so that two approvals for one target wait for each other."""
    target = rule.target
    type(target)._base_manager.select_for_update().get(pk=target.pk)
    return FeeRule.objects.select_for_update().get(pk=rule.pk)


def _require_second_person(rule: FeeRule, person, request, action: str) -> None:
    if not is_finance(person):
        raise PermissionDenied('Only finance can decide about a fee.')
    if same_person(rule.proposed_by, person):
        log_audit_event(
            action=f'payments.fee_rule.own_{action}_blocked', resource_type='fee_rule', resource_id=str(rule.pk),
            actor=person, outcome='denied', request=request,
        )
        raise PermissionDenied('You proposed this fee, so another person has to approve it.')


def approve(rule: FeeRule, person, *, request=None) -> FeeRule:
    """
    Put a proposed rule to work and close the rule it replaces at the moment the new one starts. A rule with
    an end only takes over for that time.

    A start in the past becomes now: an approval never changes what was already charged.
    """
    _require_second_person(rule, person, request, 'approval')
    with transaction.atomic():
        rule = _lock(rule)
        if rule.status != FeeRule.Status.PROPOSED:
            raise ValidationError('This proposal was already decided.')
        now = timezone.now()
        rule.starts_at = max(rule.starts_at, now)
        if rule.ends_at and rule.ends_at <= rule.starts_at:
            raise ValidationError('This proposal has already ended. Propose a new one.')
        others = FeeRule.objects.select_for_update().filter(
            status=FeeRule.Status.APPROVED, kind=rule.kind, programme=rule.programme_id,
            opportunity=rule.opportunity_id, journal=rule.journal_id,
        )
        for other in others:
            if other.ends_at and other.ends_at <= max(rule.starts_at, other.starts_at):
                continue
            if other.starts_at >= rule.starts_at:
                if rule.ends_at and rule.ends_at <= other.starts_at:
                    continue
                raise ValidationError(
                    'Another approved fee already starts later. Close that one first, or end this one before it starts.'
                )
            if rule.ends_at and (other.ends_at is None or other.ends_at > rule.ends_at):
                continue  # A fee for a limited time. The newest rule counts, and afterwards the old one again.
            _end(other, person, rule.starts_at, request, reason=f'Replaced by fee rule {rule.pk}')
        rule.status = FeeRule.Status.APPROVED
        rule.decided_by = person
        rule.decided_at = now
        rule.save()
        _audit('approved', rule, person, request)
    return rule


def decline(rule: FeeRule, person, *, request=None) -> FeeRule:
    """Refuse a proposal. The person who proposed it may take it back this way."""
    if not is_finance(person) and not same_person(rule.proposed_by, person):
        raise PermissionDenied('Only finance can decide about a fee.')
    with transaction.atomic():
        rule = _lock(rule)
        if rule.status != FeeRule.Status.PROPOSED:
            raise ValidationError('This proposal was already decided.')
        rule.status = FeeRule.Status.DECLINED
        # Two names are only recorded when two people were involved. The audit log names both cases.
        rule.decided_by = None if same_person(rule.proposed_by, person) else person
        rule.decided_at = timezone.now()
        rule.save()
        _audit('declined', rule, person, request)
    return rule


def _end(rule: FeeRule, person, at: datetime, request, *, reason: str) -> None:
    rule.ends_at = max(at, rule.starts_at)
    rule.closed_by = person
    rule.closed_at = timezone.now()
    rule.save()
    _audit('closed', rule, person, request, ends_at=rule.ends_at.isoformat(), reason=reason)


def close(rule: FeeRule, person, *, reason: str, request=None) -> FeeRule:
    """
    Stop a rule now. A closed rule stays readable, and fees that were already charged keep their amount.

    One person may close a rule, because closing never sets a new amount. A position then falls back to the
    rule of its programme or to the amount on the position, and a journal charges nothing by itself.
    """
    if not is_finance(person):
        raise PermissionDenied('Only finance can close a fee.')
    if not reason.strip():
        raise ValidationError('Write down why the fee is closed.')
    with transaction.atomic():
        rule = _lock(rule)
        now = timezone.now()
        if rule.status != FeeRule.Status.APPROVED or rule.is_over:
            raise ValidationError('This fee is not in use any more.')
        _end(rule, person, now, request, reason=reason.strip()[:300])
    return rule
