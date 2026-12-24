"""The workspace pages: requests, quotes, projects, invoices and the services a division sells."""

from __future__ import annotations

from datetime import timedelta
from functools import partial, wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from accounts.access import access_rule, allowed, can, can_anywhere
from accounts.audit import log_audit_event
from services import files, forms, invoicing, projects, quotes, requests
from services import messages as space_messages
from services.access_rules import (
    APPROVE_QUOTE,
    GRANT_ROLES,
    HANDLE_REQUEST,
    MANAGE_INVOICES,
    MANAGE_OFFERINGS,
    OPEN_WORK,
    RUN_PROJECT,
    SEE_MONEY,
    WORK_ON_PROJECT,
    WRITE_QUOTE,
    find,
    need,
)
from services.links import links_for
from services.models import (
    DataAgreement,
    Milestone,
    ProjectFile,
    Quote,
    ServiceInvoice,
    ServiceOffering,
    ServiceRequest,
)
from services.pages import Step, actions_on, download, full_requests, project_of, run_step, space, target_of
from services.states import StepRefused

PER_PAGE = 25
STAFF_ACTIONS = (OPEN_WORK, HANDLE_REQUEST, WRITE_QUOTE, SEE_MONEY, RUN_PROJECT, WORK_ON_PROJECT, MANAGE_INVOICES)


def staff_page(*actions):
    """Signed-in people who can do at least one of ``actions`` somewhere. The page shows only what they may see."""

    def decorator(view):
        @login_required
        @never_cache
        @wraps(view)
        def _wrapped(request, *args, **kwargs):
            if not any(can_anywhere(request.user, action) for action in actions):
                raise PermissionDenied('You do not have a role for the services of a division.')
            return view(request, *args, **kwargs)

        return _wrapped

    return decorator


def _back(service_request) -> str:
    return reverse('services:request', kwargs={'pk': service_request.pk})


# ------------------------------------------------------------------------------ requests


def visible_requests(user):
    rule = access_rule(user, OPEN_WORK, ServiceRequest) | access_rule(user, SEE_MONEY, ServiceRequest)
    return ServiceRequest.objects.filter(rule)


@staff_page(OPEN_WORK, SEE_MONEY)
def request_list_view(request):
    rows = visible_requests(request.user).select_related('division', 'organization', 'taken_by')
    status, words = request.GET.get('status', ''), request.GET.get('q', '').strip()[:100]
    if status == 'open':
        rows = rows.filter(status__in=ServiceRequest.OPEN)
    elif status in ServiceRequest.Status.values:
        rows = rows.filter(status=status)
    else:
        status = ''
    if words:
        rows = rows.filter(
            Q(reference__icontains=words) | Q(organization_name__icontains=words)
            | Q(organization__name__icontains=words) | Q(service_name__icontains=words)
        )
    return render(request, 'services/desk/requests.html', {
        'page_obj': Paginator(rows, PER_PAGE).get_page(request.GET.get('page')),
        'status': status,
        'q': words,
        'statuses': [('open', 'All open'), *ServiceRequest.Status.choices],
        'filter_query': urlencode({'q': words, 'status': status}),
    })


def _step(function, words: str, **fixed):
    """A step on the request itself that needs nothing but the click."""
    return Step(lambda request, record, form, target: function(record, by=request.user, request=request, **fixed) and words)


def _scope(request, record, form, target):
    requests.save_scope(record, by=request.user, request=request, **form.cleaned_data)
    return 'Saved.'


def _client_space(request, record, form, target):
    requests.open_client_space(record, by=request.user, request=request, **form.choice())
    return 'The client space is open, and the client has been told by email.'


def _decline(request, record, form, target):
    requests.decline(record, reason=form.cleaned_data['reason'], by=request.user, request=request)
    return 'The request is declined, and the client has been told by email.'


def _message(request, record, form, target):
    space_messages.send_message(
        record, form.cleaned_data['body'], by=request.user, from_client=False, request=request
    )
    return 'Message sent.'


def _upload(request, record, form, target):
    files.add_files(
        record, form.cleaned_data['files'], note=form.cleaned_data['note'], by=request.user, from_client=False,
        request=request,
    )
    return 'Uploaded. The files open after a malware check.'


def _quote_step(function, words: str, with_reason: bool = False):
    def run(request, record, form, target):
        quote = target_of(record.quotes.all(), target)
        reason = {'reason': form.cleaned_data['reason']} if with_reason else {}
        function(quote, by=request.user, request=request, **reason)
        return words

    return Step(run, partial(forms.ReasonForm, required=False) if with_reason else None)


def _milestones(record):
    return Milestone.objects.filter(engagement__request=record).select_related('engagement__request')


def _deliver(request, record, form, target):
    projects.deliver(
        target_of(_milestones(record), target), note=form.cleaned_data['note'], uploads=form.cleaned_data['files'],
        by=request.user, request=request,
    )
    return 'Delivered. The client has been told by email.'


def _add_round(request, record, form, target):
    projects.add_change_round(target_of(_milestones(record), target), by=request.user, request=request)
    return 'One more round of changes is possible.'


def _engagement(record):
    engagement = getattr(record, 'engagement', None)
    if engagement is None:
        raise StepRefused('There is no project yet.')
    return engagement


def _agreement(request, record, form, target):
    projects.record_data_agreement(_engagement(record), details=form.cleaned_data, by=request.user, request=request)
    return 'The data agreement is recorded.'


def _end_agreement(request, record, form, target):
    rows = DataAgreement.objects.filter(engagement__request=record).select_related('engagement__request')
    projects.end_data_agreement(target_of(rows, target), by=request.user, request=request)
    return 'The data agreement has ended. Uploads of personal data are closed.'


def _personal_data(request, record, form, target):
    projects.mark_personal_data(_engagement(record), by=request.user, request=request)
    return 'The project is marked as holding personal data.'


def _cancel(request, record, form, target):
    projects.cancel_project(
        _engagement(record), reason=form.cleaned_data['reason'], by=request.user, request=request
    )
    return 'The project is cancelled.'


def _add_member(request, record, form, target):
    person = projects.add_member(_engagement(record), form.cleaned_data['email'], by=request.user, request=request)
    return f'{person} is on the team.'


def _remove_member(request, record, form, target):
    projects.remove_member(_engagement(record), target, by=request.user, request=request)
    return 'This person is no longer on the team.'


def _remove_file(request, record, form, target):
    rows = ProjectFile.objects.filter(engagement__request=record).select_related('engagement__request')
    files.remove_file(target_of(rows, target), by=request.user, request=request)
    return 'The file is deleted.'


STEPS = {
    'take': _step(requests.take, 'You look after this request now.'),
    'scope': Step(_scope, forms.ScopeForm),
    'decline': Step(_decline, forms.ReasonForm),
    'message': Step(_message, forms.MessageForm),
    'upload': Step(_upload, forms.UploadForm),
    'remove-file': Step(_remove_file),
    'submit-quote': _quote_step(quotes.submit, 'The quote is waiting for approval by a second person.'),
    'approve-quote': _quote_step(quotes.approve, 'Approved. The quote has been sent to the client.'),
    'return-quote': _quote_step(quotes.send_back, 'The quote is a draft again.', with_reason=True),
    'withdraw-quote': _quote_step(quotes.withdraw_quote, 'The quote is withdrawn.', with_reason=True),
    'deliver': Step(_deliver, forms.DeliveryForm),
    'add-round': Step(_add_round),
    'agreement': Step(_agreement, forms.DataAgreementForm),
    'end-agreement': Step(_end_agreement),
    'personal-data': Step(_personal_data),
    'cancel': Step(_cancel, forms.ReasonForm),
    'add-member': Step(_add_member, forms.MemberForm),
    'remove-member': Step(_remove_member),
}


@staff_page(OPEN_WORK, SEE_MONEY)
def request_view(request, pk):
    record = find(request, (OPEN_WORK, SEE_MONEY), full_requests(), pk=pk)
    existing = []
    if record.organization_id is None and record.status == ServiceRequest.Status.SCOPING:
        existing = requests.organizations_of_requester(record)
    shown_again = {}
    if request.method == 'POST':
        steps = {**STEPS, 'client-space': Step(_client_space, partial(_client_space_form, existing))}
        response, shown_again = run_step(request, steps, record, back=_back(record))
        if response:
            return response
        record = full_requests().get(pk=pk)

    actions = actions_on(request.user, record, STAFF_ACTIONS)
    engagement = project_of(record)
    quote_rows = list(
        record.quotes.select_related('submitted_by', 'approved_by').prefetch_related('milestones')
    ) if SEE_MONEY in actions or WRITE_QUOTE in actions else []
    waiting = next((quote for quote in quote_rows if quote.status == Quote.Status.REVIEW), None)
    context = {
        'record': record,
        'engagement': engagement,
        'quotes': quote_rows,
        'in_preparation': next((quote for quote in quote_rows if quote.status in Quote.IN_PREPARATION), None),
        'may_approve': bool(waiting and can(request.user, APPROVE_QUOTE, waiting)),
        'may': {action.partition('.')[2]: True for action in actions},
        'forms': shown_again,
        'team': [],
        'invoices': [],
        'links': links_for('desk', request.user, engagement),
        **_new_forms(record, existing, engagement),
    }
    if OPEN_WORK in actions:
        context |= space(request, record, engagement, actions)
        if engagement:
            context['team'] = projects.team(engagement)
            context['may_grant'] = can(request.user, GRANT_ROLES, engagement)
    if SEE_MONEY in actions and engagement:
        context['invoices'] = engagement.invoices.select_related('milestone')
    return render(request, 'services/desk/request.html', context)


def _client_space_form(existing, *args, **kwargs):
    return forms.ClientSpaceForm(*args, existing=existing, **kwargs)


def _new_forms(record, existing, engagement) -> dict:
    """Empty forms. The template shows one only when its step is possible, or the one with a mistake instead."""
    return {
        'scope_form': forms.ScopeForm(initial={
            'personal_data': {True: 'yes', False: 'no'}.get(record.personal_data, ''), 'legal_note': record.legal_note,
        }),
        'space_form': forms.ClientSpaceForm(existing=existing, initial={'name': record.organization_name}),
        'decline_form': forms.ReasonForm(),
        'note_form': forms.ReasonForm(label='Note', required=False),
        'message_form': forms.MessageForm(),
        'upload_form': forms.UploadForm(),
        'delivery_form': forms.DeliveryForm(),
        'agreement_form': forms.DataAgreementForm(),
        'member_form': forms.MemberForm(),
    }


@staff_page(OPEN_WORK)
def file_view(request, pk):
    row = find(request, (OPEN_WORK,), ProjectFile.objects.select_related('engagement__request'), pk=pk)
    return download(request, row, back=_back(row.engagement.request))


# ------------------------------------------------------------------------------ writing a quote


@staff_page(WRITE_QUOTE)
def quote_edit_view(request, pk):
    """Write the draft of a request. A new version starts as a copy of the latest quote."""
    record = find(request, (WRITE_QUOTE,), full_requests(), pk=pk)
    latest = record.quotes.prefetch_related('milestones').first()
    draft = latest if latest and latest.status == Quote.Status.DRAFT else None
    initial = {}
    if draft is None:
        initial = {
            'valid_until': timezone.localdate() + timedelta(days=30),
            **({name: getattr(latest, name) for name in ('currency', 'payment_days', 'terms')} if latest else {}),
        }
    data = request.POST if request.method == 'POST' else None
    form = forms.QuoteForm(data, instance=draft or Quote(), initial=initial)
    rows = forms.milestone_formset(data, quote=latest)
    if request.method == 'POST' and form.is_valid() and rows.is_valid():
        try:
            quote = quotes.save_draft(
                record, quote=draft, details=form.cleaned_data, milestones=rows.milestones(), by=request.user,
                request=request,
            )
        except StepRefused as refusal:
            form.add_error(None, str(refusal))
        else:
            messages.success(request, f'Quote {quote.version} is saved as a draft.')
            return redirect(f'{_back(record)}#quotes')
    return render(request, 'services/desk/quote_form.html', {
        'record': record, 'draft': draft, 'form': form, 'milestones': rows,
    })


# ------------------------------------------------------------------------------ invoices


@staff_page(SEE_MONEY)
def invoice_list_view(request):
    rows = allowed(request.user, SEE_MONEY, ServiceInvoice.objects.select_related('engagement__request__division'))
    status = request.GET.get('status', '')
    if status == 'overdue':
        rows = rows.filter(status=ServiceInvoice.Status.ISSUED, due_on__lt=timezone.localdate())
    elif status in ServiceInvoice.Status.values:
        rows = rows.filter(status=status)
    else:
        status = ''
    return render(request, 'services/desk/invoices.html', {
        'page_obj': Paginator(rows, PER_PAGE).get_page(request.GET.get('page')),
        'status': status,
        'statuses': [*ServiceInvoice.Status.choices, ('overdue', 'Late')],
        'filter_query': urlencode({'status': status}),
    })


def _bank_payment(request, invoice, form, target):
    invoicing.record_bank_payment(
        invoice, bank_reference=form.cleaned_data['bank_reference'], by=request.user, request=request
    )
    return 'The payment is recorded.'


def _void(request, invoice, form, target):
    invoicing.void_invoice(invoice, reason=form.cleaned_data['reason'][:500], by=request.user, request=request)
    return 'The invoice is cancelled.'


def _reissue(request, invoice, form, target):
    new = invoicing.reissue(invoice, by=request.user, request=request)
    messages.success(request, f'Invoice {new.number} is made.')
    return redirect('services:invoice', pk=new.pk)


INVOICE_STEPS = {
    'bank-payment': Step(_bank_payment, forms.BankPaymentForm),
    'void': Step(_void, forms.ReasonForm),
    'reissue': Step(_reissue),
}


@staff_page(SEE_MONEY)
def invoice_view(request, pk):
    rows = ServiceInvoice.objects.select_related('engagement__request__division', 'milestone', 'settled_by')
    invoice = find(request, (SEE_MONEY,), rows, pk=pk)
    shown_again = {}
    if request.method == 'POST':
        response, shown_again = run_step(
            request, INVOICE_STEPS, invoice, back=reverse('services:invoice', kwargs={'pk': pk})
        )
        if response:
            return response
        invoice = rows.get(pk=pk)
    return render(request, 'services/desk/invoice.html', {
        'invoice': invoice,
        'may_manage': can(request.user, MANAGE_INVOICES, invoice),
        'may_reissue': invoice.status == ServiceInvoice.Status.VOID
        and not invoice.milestone.invoices.exclude(status=ServiceInvoice.Status.VOID).exists(),
        'forms': shown_again,
        'bank_form': forms.BankPaymentForm(),
        'void_form': forms.ReasonForm(),
    })


# ------------------------------------------------------------------------------ the services themselves


@staff_page(MANAGE_OFFERINGS)
def offering_list_view(request):
    rows = allowed(request.user, MANAGE_OFFERINGS, ServiceOffering.objects.select_related('division')).order_by(
        'division__name', 'position', 'name', 'pk'
    )
    return render(request, 'services/desk/offerings.html', {
        'page_obj': Paginator(rows, PER_PAGE).get_page(request.GET.get('page')),
    })


@staff_page(MANAGE_OFFERINGS)
def offering_edit_view(request, pk=None):
    offering = find(request, (MANAGE_OFFERINGS,), ServiceOffering.objects.select_related('division'), pk=pk) if pk else None
    form = forms.OfferingForm(request.POST or None, instance=offering, user=request.user)
    if request.method == 'POST' and form.is_valid():
        if offering is None:
            need(request.user, MANAGE_OFFERINGS, form.cleaned_data['division'], request=request)
        offering = form.save()
        log_audit_event(
            action='services.offering_saved', resource_type='service_offering', resource_id=str(offering.pk),
            request=request,
            metadata={'division': offering.division.slug, 'active': offering.is_active, 'changed': form.changed_data},
        )
        messages.success(request, f'"{offering.name}" is saved.')
        return redirect('services:offerings')
    return render(request, 'services/desk/offering_form.html', {'form': form, 'offering': offering})

