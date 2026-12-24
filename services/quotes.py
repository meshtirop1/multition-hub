"""Steps 3 and 4: a price with milestones, approved by a second person, and the client's agreement."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from accounts.access import can
from services.access_rules import APPROVE_QUOTE, CLIENT_MONEY, DECIDE, HANDLE_REQUEST, WRITE_QUOTE, need, step
from services.models import MAX_MONEY, Engagement, Milestone, Quote, QuoteMilestone, ServiceRequest
from services.notifications import client_people, record, tell_client, tell_staff
from services.requests import lock
from services.states import StepRefused, move

Status = Quote.Status
MAX_MILESTONES = 30


def _locked(quote: Quote) -> tuple[ServiceRequest, Quote]:
    service_request = lock(quote.request)
    fresh = Quote.objects.get(pk=quote.pk)
    fresh.request = service_request
    return service_request, fresh


@step
def save_draft(service_request, *, quote: Quote | None = None, details: dict, milestones: list[dict], by, request=None):
    """
    Write a new version, or change the open draft. The total is always the sum of the milestones.

    While the client looks at an older quote, a new version can be prepared. The old one is closed when the
    new one is sent.
    """
    need(by, WRITE_QUOTE, service_request, request=request)
    service_request = lock(service_request)
    if service_request.status not in (ServiceRequest.Status.SCOPING, ServiceRequest.Status.QUOTED):
        raise StepRefused('Quotes can be written while the request is being discussed.')
    if not 1 <= len(milestones) <= MAX_MILESTONES:
        raise StepRefused(f'A quote needs between 1 and {MAX_MILESTONES} milestones.')
    if quote is None:
        if service_request.quotes.filter(status__in=Quote.IN_PREPARATION).exists():
            raise StepRefused('There is already a quote in preparation.')
        latest = service_request.quotes.aggregate(latest=Max('version'))['latest'] or 0
        quote = Quote(request=service_request, version=latest + 1)
    else:
        quote = Quote.objects.get(pk=quote.pk, request=service_request)
        if quote.status != Status.DRAFT:
            raise StepRefused('Only a draft can be changed. Take the quote back, or write a new version.')
    total = sum((milestone['amount'] for milestone in milestones), Decimal('0.00'))
    if total > MAX_MONEY:
        raise StepRefused(f'The total of the milestones cannot be more than {MAX_MONEY:,.2f}.')
    for name in ('currency', 'terms', 'valid_until', 'payment_days'):
        setattr(quote, name, details[name])
    quote.total = total
    quote.save()
    quote.writers.add(by)
    quote.milestones.all().delete()
    for position, milestone in enumerate(milestones, start=1):
        QuoteMilestone(quote=quote, position=position, **milestone).save()
    record('quote_saved', service_request, by=by, request=request, version=quote.version)
    return quote


@step
def submit(quote: Quote, *, by, request=None) -> Quote:
    """Hand the draft to a second person."""
    need(by, WRITE_QUOTE, quote, request=request)
    service_request, quote = _locked(quote)
    _check_ready(service_request, quote)
    quote.writers.add(by)
    move(quote, Status.REVIEW, submitted_by=by, submitted_at=timezone.now(), note='')
    record('quote_submitted', service_request, by=by, request=request, version=quote.version)
    tell_staff(
        service_request, APPROVE_QUOTE, 'Quote to approve', 'A quote is waiting for your approval.', record=quote
    )
    return quote


def _check_ready(service_request, quote) -> None:
    if service_request.personal_data is None:
        raise StepRefused('First decide whether the work involves personal data.')
    if service_request.organization_id is None or not service_request.organization.is_active:
        raise StepRefused('First open the client space, so that the client can answer the quote.')
    if not client_people(service_request, DECIDE).exists():
        raise StepRefused('Nobody at the client can accept a quote. A group administrator must appoint a client owner.')
    if quote.is_past_end:
        raise StepRefused('The last day to accept this quote has passed. Choose a later day.')


@step
def send_back(quote: Quote, *, reason: str = '', by, request=None) -> Quote:
    """The approver returns the quote with a reason, or the writers take it back themselves."""
    if not can(by, WRITE_QUOTE, quote):
        need(by, APPROVE_QUOTE, quote, request=request)
    service_request, quote = _locked(quote)
    writer = quote.submitted_by
    move(quote, Status.DRAFT, note=reason)
    record('quote_sent_back', service_request, by=by, request=request, version=quote.version)
    if writer and writer != by:
        tell_staff(service_request, WRITE_QUOTE, 'Quote sent back', 'A quote was sent back with a note.')
    return quote


@step
def approve(quote: Quote, *, by, request=None) -> Quote:
    """A second person agrees, and the quote goes to the client. An older open quote is closed."""
    need(by, APPROVE_QUOTE, quote, request=request)
    service_request, quote = _locked(quote)
    # Asked again under the lock: somebody may have become a writer of this quote a moment ago.
    need(by, APPROVE_QUOTE, quote, request=request)
    _check_ready(service_request, quote)
    now = timezone.now()
    for old in service_request.quotes.filter(status=Status.SENT):
        move(old, Status.REPLACED, closed_at=now)
    move(quote, Status.SENT, approved_by=by, sent_at=now)
    if service_request.status != ServiceRequest.Status.QUOTED:
        move(service_request, ServiceRequest.Status.QUOTED)
    record('quote_sent', service_request, by=by, request=request, version=quote.version)
    tell_client(service_request, 'Your quote is ready', 'A quote is waiting for your answer.', action=CLIENT_MONEY)
    return quote


def _back_to_discussion(service_request) -> None:
    if service_request.status == ServiceRequest.Status.QUOTED:
        move(service_request, ServiceRequest.Status.SCOPING)


@step
def withdraw_quote(quote: Quote, *, reason: str = '', by, request=None) -> Quote:
    need(by, WRITE_QUOTE, quote, request=request)
    service_request, quote = _locked(quote)
    was_sent = quote.status == Status.SENT
    move(quote, Status.WITHDRAWN, closed_at=timezone.now(), note=reason)
    record('quote_withdrawn', service_request, by=by, request=request, version=quote.version)
    if was_sent:
        _back_to_discussion(service_request)
        tell_client(service_request, 'Quote withdrawn', 'We withdrew a quote.', action=CLIENT_MONEY)
    return quote


@step
def decline_quote(quote: Quote, *, reason: str = '', by, request=None) -> Quote:
    """The client does not want this quote. The discussion goes on."""
    need(by, DECIDE, quote, request=request)
    service_request, quote = _locked(quote)
    move(quote, Status.DECLINED, closed_at=timezone.now(), answered_by=by, note=reason)
    _back_to_discussion(service_request)
    record('quote_declined', service_request, by=by, request=request, version=quote.version)
    tell_staff(service_request, WRITE_QUOTE, 'Quote declined', 'The client declined the quote.')
    return quote


@step
def accept_quote(quote: Quote, *, full_name: str, by, request=None) -> Engagement:
    """
    Step 4. The client agrees, and the project opens with a copy of the price, the terms and the milestones.

    From here on nothing reads the price from the quote.
    """
    need(by, DECIDE, quote, request=request)
    service_request, quote = _locked(quote)
    if quote.status == Status.SENT and quote.is_past_end:
        raise StepRefused('The last day to accept this quote has passed. Please ask us for a new one.')
    now = timezone.now()
    move(
        quote, Status.ACCEPTED, only_if=Q(valid_until__gte=timezone.localdate()), closed_at=now, answered_by=by
    )
    move(service_request, ServiceRequest.Status.AGREED, closed_at=now)
    for draft in service_request.quotes.filter(status__in=Quote.IN_PREPARATION):
        move(draft, Status.WITHDRAWN, closed_at=now, note='The client accepted an earlier quote.')
    engagement = Engagement.objects.create(
        request=service_request,
        quote=quote,
        name=f'{service_request.service_name} ({service_request.reference})',
        currency=quote.currency,
        total=quote.total,
        terms=quote.terms,
        payment_days=quote.payment_days,
        personal_data=service_request.personal_data,
        accepted_by=by,
        accepted_name=full_name,
        accepted_at=now,
    )
    Milestone.objects.bulk_create(
        Milestone(
            engagement=engagement,
            position=item.position,
            title=item.title,
            description=item.description,
            amount=item.amount,
            due_on=item.due_on,
            change_rounds=item.change_rounds,
        )
        for item in quote.milestones.all()
    )
    record(
        'quote_accepted', service_request, by=by, request=request, version=quote.version, total=str(quote.total),
        currency=quote.currency, project=str(engagement.pk),
    )
    tell_staff(service_request, HANDLE_REQUEST, 'Quote accepted', 'The client accepted the quote. The project is open.')
    tell_client(service_request, 'Your project is open', 'Thank you. You accepted the quote and the project is open.')
    return engagement


def expire_old_quotes(today: date | None = None) -> int:
    """Close the quotes whose last day has passed. One failure does not stop the rest."""
    today = today or timezone.localdate()
    closed = 0
    for quote in Quote.objects.filter(status=Status.SENT, valid_until__lt=today).select_related('request'):
        with transaction.atomic():
            service_request, quote = _locked(quote)
            try:
                move(quote, Status.EXPIRED, closed_at=timezone.now())
            except StepRefused:
                continue  # The client or a colleague was faster.
            _back_to_discussion(service_request)
            record('quote_expired', service_request, version=quote.version)
            tell_staff(service_request, WRITE_QUOTE, 'Quote expired', 'A quote was not answered in time.')
            tell_client(
                service_request, 'Quote expired', 'The last day to accept our quote has passed.', action=CLIENT_MONEY
            )
            closed += 1
    return closed
