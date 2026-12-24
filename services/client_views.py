"""The client space inside the partner portal: requests, projects and invoices of the own organization."""

from __future__ import annotations

from functools import partial, wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from accounts.access import allowed
from multition.addresses import main_url
from payments import paystack
from payments.discounts import redemption_for
from research.models import PartnerOrganization
from services import colleagues, files, forms, invoicing, projects, quotes, requests
from services import messages as space_messages
from services.access_rules import (
    CLIENT_MONEY,
    CLIENT_REVIEWER,
    DECIDE,
    GRANT_REVIEWER,
    OPEN_SPACE,
    TAKE_PART,
    find,
    ids_with,
    is_client,
)
from services.links import links_for
from services.models import Deliverable, ProjectFile, Quote, ServiceInvoice, ServiceRequest
from services.pages import Step, actions_on, download, full_requests, project_of, run_step, space, target_of
from services.states import StepRefused

PER_PAGE = 20


def client_page(view):
    @login_required
    @never_cache
    @wraps(view)
    def _wrapped(request, *args, **kwargs):
        if not is_client(request.user):
            raise PermissionDenied('These pages are for the people of a client.')
        return view(request, *args, **kwargs)

    return _wrapped


def _back(service_request) -> str:
    return reverse('partner_portal:service_request', kwargs={'pk': service_request.pk})


@client_page
def request_list_view(request):
    rows = allowed(request.user, OPEN_SPACE, ServiceRequest.objects.select_related('organization', 'engagement'))
    return render(request, 'services/client/requests.html', {
        'page_obj': Paginator(rows, PER_PAGE).get_page(request.GET.get('page')),
    })


# ------------------------------------------------------------------------------ one request and its project


def _sent_quotes(record):
    return record.quotes.filter(sent_at__isnull=False)


def _withdraw(request, record, form, target):
    requests.withdraw(record, reason=form.cleaned_data['reason'], by=request.user, request=request)
    return 'Your request is withdrawn.'


def _accept_quote(request, record, form, target):
    quotes.accept_quote(
        target_of(_sent_quotes(record), target), full_name=form.cleaned_data['full_name'], by=request.user,
        request=request,
    )
    return 'Thank you. The project is open.'


def _decline_quote(request, record, form, target):
    quotes.decline_quote(
        target_of(_sent_quotes(record), target), reason=form.cleaned_data['reason'], by=request.user, request=request
    )
    return 'You declined the quote. We will be in touch.'


def _deliveries(record):
    return Deliverable.objects.filter(milestone__engagement__request=record).select_related(
        'milestone__engagement__request'
    )


def _accept_delivery(request, record, form, target):
    projects.accept_delivery(target_of(_deliveries(record), target), by=request.user, request=request)
    return 'Thank you. You accepted this delivery.'


def _ask_changes(request, record, form, target):
    projects.ask_for_changes(
        target_of(_deliveries(record), target), note=form.cleaned_data['reason'], by=request.user, request=request
    )
    return 'We received your request for changes.'


def _message(request, record, form, target):
    space_messages.send_message(record, form.cleaned_data['body'], by=request.user, from_client=True, request=request)
    return 'Message sent.'


def _upload(request, record, form, target):
    files.add_files(
        record, form.cleaned_data['files'], note=form.cleaned_data['note'], by=request.user, from_client=True,
        request=request,
    )
    return 'Uploaded. We check each file for malware before anybody can open it.'


def _remove_file(request, record, form, target):
    rows = ProjectFile.objects.filter(engagement__request=record).select_related('engagement__request')
    files.remove_file(target_of(rows, target), by=request.user, request=request)
    return 'The file is deleted.'


STEPS = {
    'withdraw': Step(_withdraw, partial(forms.ReasonForm, required=False)),
    'accept-quote': Step(_accept_quote, forms.AcceptQuoteForm),
    'decline-quote': Step(_decline_quote, partial(forms.ReasonForm, required=False)),
    'accept-delivery': Step(_accept_delivery),
    'ask-changes': Step(_ask_changes, partial(forms.ReasonForm, label='What should change?')),
    'message': Step(_message, forms.MessageForm),
    'upload': Step(_upload, forms.UploadForm),
    'remove-file': Step(_remove_file),
}


@client_page
def request_view(request, pk):
    record = find(request, (OPEN_SPACE,), full_requests(), pk=pk)
    shown_again = {}
    if request.method == 'POST':
        response, shown_again = run_step(request, STEPS, record, back=_back(record))
        if response:
            return response
        record = full_requests().get(pk=pk)
    actions = actions_on(request.user, record, (TAKE_PART, DECIDE, CLIENT_MONEY))
    engagement = project_of(record)
    quote_rows = []
    if CLIENT_MONEY in actions:
        quote_rows = list(allowed(request.user, CLIENT_MONEY, Quote.objects.filter(request=record)).prefetch_related('milestones'))
    return render(request, 'services/client/request.html', {
        'record': record,
        'engagement': engagement,
        'open_quote': next((q for q in quote_rows if q.status == Quote.Status.SENT and not q.is_past_end), None),
        'accepted_quote': next((q for q in quote_rows if q.status == Quote.Status.ACCEPTED), None),
        'old_quotes': [
            q for q in quote_rows
            if q.status not in (Quote.Status.SENT, Quote.Status.ACCEPTED) or (q.status == Quote.Status.SENT and q.is_past_end)
        ],
        'invoices': (
            engagement.invoices.select_related('milestone') if engagement and CLIENT_MONEY in actions else []
        ),
        'may': {action.partition('.')[2]: True for action in actions},
        'links': links_for('client', request.user, engagement),
        'forms': shown_again,
        'accept_form': forms.AcceptQuoteForm(initial={'full_name': request.user.full_name}),
        'decline_form': forms.ReasonForm(label='Why? (you can leave this empty)', required=False),
        'changes_form': forms.ReasonForm(label='What should change?'),
        'withdraw_form': forms.ReasonForm(label='Why? (you can leave this empty)', required=False),
        'message_form': forms.MessageForm(),
        'upload_form': forms.UploadForm(),
        **space(request, record, engagement, actions),
    })


@client_page
def file_view(request, pk):
    row = find(request, (OPEN_SPACE,), ProjectFile.objects.select_related('engagement__request'), pk=pk)
    return download(request, row, back=_back(row.engagement.request))


# ------------------------------------------------------------------------------ colleagues


def _invite(request, organizations, form, target):
    email = form.cleaned_data['email']
    colleagues.invite(
        target_of(organizations, target), email=email, full_name=form.cleaned_data['full_name'], by=request.user,
        request=request,
    )
    return f'We sent an email to {email}.'


def _remove_colleague(request, organizations, form, target):
    reviewers = colleagues.people(organizations.values_list('pk', flat=True)).filter(role__slug=CLIENT_REVIEWER)
    grant = target_of(reviewers, target)
    colleagues.remove(grant, by=request.user, request=request)
    return f'{grant.user.email} can no longer open the client space.'


def _leave(request, organizations, form, target):
    colleagues.leave(target_of(organizations, target), by=request.user, request=request)
    messages.success(request, 'You are no longer an owner of this client.')
    return redirect('partner_portal:dashboard')


COLLEAGUE_STEPS = {
    'invite': Step(_invite, forms.ColleagueForm),
    'remove-colleague': Step(_remove_colleague),
    'leave': Step(_leave),
}


@client_page
def colleague_view(request):
    """One block for each client the person is an owner of. Almost everybody has one."""
    # From the roles and not from being a superuser, who would see every client here.
    organizations = PartnerOrganization.objects.filter(
        pk__in=ids_with(request.user, GRANT_REVIEWER, 'client'), is_active=True
    )
    if not organizations:
        raise PermissionDenied('Only an owner of a client can open this page.')
    shown_again = {}
    if request.method == 'POST':
        response, shown_again = run_step(
            request, COLLEAGUE_STEPS, organizations, back=reverse('partner_portal:service_colleagues')
        )
        if response:
            return response
    grants = list(colleagues.people([organization.pk for organization in organizations]))
    return render(request, 'services/client/colleagues.html', {
        'clients': [
            (organization, [grant for grant in grants if grant.scope_id == str(organization.pk)])
            for organization in organizations
        ],
        'reviewer': CLIENT_REVIEWER,
        'forms': shown_again,
        'colleague_form': forms.ColleagueForm(),
    })


# ------------------------------------------------------------------------------ invoices


def _invoices():
    return ServiceInvoice.objects.select_related('engagement__request__organization', 'milestone')


@client_page
def invoice_list_view(request):
    rows = allowed(request.user, CLIENT_MONEY, _invoices())
    return render(request, 'services/client/invoices.html', {
        'page_obj': Paginator(rows, PER_PAGE).get_page(request.GET.get('page')),
    })


def _pay(request, invoice, form, target):
    address = reverse('partner_portal:service_invoice', kwargs={'pk': invoice.pk})
    checkout = invoicing.start_checkout(
        invoice, by=request.user, request=request,
        callback_url=main_url(
            request, reverse('partner_portal:service_invoice_verify', kwargs={'pk': invoice.pk})
        ),
    )
    if checkout['mode'] == 'live' and checkout['authorization_url']:
        return redirect(checkout['authorization_url'])
    if checkout['mode'] == 'sandbox':
        done, words = paystack.simulate_sandbox_success(
            checkout['reference'], invoice.total, invoice.currency, request=request
        )
        (messages.success if done else messages.error)(request, f'Local sandbox (no money moved): {words}')
        return redirect(address)
    if checkout['mode'] == 'unavailable':
        raise StepRefused('Online payment is not available at the moment. Please send us a message.')
    raise StepRefused('The payment page could not be opened. Please try again in a few minutes.')


def _discount(request, invoice, form, target):
    return invoicing.apply_discount(
        invoice, request.POST.get('discount_code', ''), by=request.user, request=request
    )


# "action" is the name the shared discount form uses.
INVOICE_STEPS = {'pay': Step(_pay), 'discount': Step(_discount)}


@client_page
def invoice_view(request, pk):
    invoice = find(request, (CLIENT_MONEY,), _invoices(), pk=pk)
    if request.method == 'POST':
        response, _forms = run_step(
            request, INVOICE_STEPS, invoice, back=reverse('partner_portal:service_invoice', kwargs={'pk': pk})
        )
        return response
    return render(request, 'services/client/invoice.html', {
        'invoice': invoice,
        'discount': redemption_for(invoicing.discount_key(invoice)),
        'online_payment': paystack.online_payments_available(),
        'unmatched_payment': invoicing.UNMATCHED if invoice.has_unmatched_payment else '',
    })


@client_page
def invoice_verify_view(request, pk):
    """The payer comes back from Paystack. Only a reference that was started for this invoice counts."""
    invoice = find(request, (CLIENT_MONEY,), _invoices(), pk=pk)
    reference = (request.GET.get('reference') or request.GET.get('trxref') or '').strip()
    if invoicing.is_own_checkout(invoice, reference):
        done, words = paystack.confirm_reference(reference, request=request)
        if words != invoicing.UNMATCHED:  # The page of the invoice says that itself, for as long as it is true.
            (messages.success if done else messages.info)(request, words)
    else:
        messages.error(request, 'This payment does not belong to the invoice.')
    return redirect('partner_portal:service_invoice', pk=invoice.pk)


@client_page
def invoice_receipt_view(request, pk):
    invoice = find(request, (CLIENT_MONEY,), _invoices(), pk=pk)
    if invoice.status != ServiceInvoice.Status.PAID:
        messages.error(request, 'There is a receipt once the invoice is paid.')
        return redirect('partner_portal:service_invoice', pk=invoice.pk)
    response = HttpResponse(invoicing.receipt_text(invoice), content_type='text/plain; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{invoice.number}.txt"'
    return response
