"""
What the page of a request has in common for both sides.

A page shows everything about one request and takes every step on it: a form posts its ``step`` back to the
same address. A form with a mistake is shown again with what was typed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Prefetch
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect

from accounts.access import can
from payments.discounts import DiscountError
from services import files
from services import messages as space_messages
from services.models import DataAgreement, Deliverable, Engagement, ProjectFile, ServiceRequest
from services.states import StepRefused

MESSAGES_PER_PAGE = 10
FILES_PER_PAGE = 20


@dataclass(frozen=True)
class Step:
    """``run(request, record, form, target)`` does the step and returns the words to show, or a response."""

    run: Callable
    form: Callable | None = None


def run_step(request, steps: dict[str, Step], record, *, back: str):
    """
    Do the posted step. Returns ``(response, {})``, or ``(None, {key: form})`` when a form must be shown again.

    The key is the step, followed by ``-<target>`` for a form that belongs to one milestone or quote.
    """
    name, target = request.POST.get('step', ''), request.POST.get('target', '')
    step = steps.get(name)
    if step is None:
        raise Http404
    form = step.form(request.POST, request.FILES or None) if step.form else None
    if form is not None and not form.is_valid():
        return None, {f'{name}-{target}' if target else name: form}
    try:
        answer = step.run(request, record, form, target)
    except (StepRefused, DiscountError) as refusal:
        if form is None:
            messages.error(request, str(refusal))
            return redirect(back), {}
        form.add_error(None, str(refusal))
        return None, {f'{name}-{target}' if target else name: form}
    if isinstance(answer, HttpResponse):
        return answer, {}
    messages.success(request, answer)
    return redirect(back), {}


def target_of(queryset, target: str):
    """The milestone, quote or delivery a form points to. It must belong to the record of the page."""
    try:
        return get_object_or_404(queryset, pk=target)
    except (ValueError, ValidationError):  # Not a number, or not a UUID.
        raise Http404 from None


def actions_on(user, record, actions) -> set[str]:
    return {action for action in actions if can(user, action, record)}


def full_requests():
    """Requests with everything the page shows, in a fixed number of queries."""
    return ServiceRequest.objects.select_related('division', 'offering', 'organization', 'taken_by')


def project_of(service_request) -> Engagement | None:
    engagement = (
        Engagement.objects.filter(request=service_request)
        .prefetch_related(
            Prefetch('data_agreements', DataAgreement.objects.select_related('recorded_by')),
            Prefetch(
                'milestones__deliverables',
                Deliverable.objects.select_related('delivered_by', 'answered_by').prefetch_related('files'),
            ),
        )
        .first()
    )
    if engagement:
        engagement.request = service_request
    return engagement


def space(request, service_request, engagement, actions) -> dict:
    """The messages and files of the client space, one page of each."""
    message_rows = service_request.messages.select_related('author')
    context = {
        'space_messages': Paginator(message_rows, MESSAGES_PER_PAGE).get_page(request.GET.get('messages')),
        'messages_closed': space_messages.why_closed(service_request),
        'uploads_closed': files.why_closed(engagement),
        'files': None,
    }
    if engagement:
        rows = ProjectFile.objects.filter(engagement=engagement).select_related('uploaded_by', 'deliverable__milestone')
        page = Paginator(rows, FILES_PER_PAGE).get_page(request.GET.get('files'))
        for row in page:
            row.may_remove = files.may_remove(request.user, row, actions=actions)
        context['files'] = page
    return context


def download(request, row: ProjectFile, *, back: str) -> HttpResponse:
    """Every file leaves the site through here: decrypted, as an attachment, and kept by no cache."""
    try:
        content = files.read_file(row, by=request.user, request=request)
    except StepRefused as refusal:
        messages.error(request, str(refusal))
        return redirect(back)
    response = HttpResponse(content, content_type=row.content_type)
    # The name was cleaned at upload and holds only letters, digits, dots, dashes and underscores.
    response['Content-Disposition'] = f'attachment; filename="{row.name}"'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "default-src 'none'; sandbox"
    response['Cache-Control'] = 'private, no-store'
    return response
