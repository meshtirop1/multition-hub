"""The workspace pages of contracts: the list, a new one, and one contract with its calls."""

from __future__ import annotations

from functools import partial
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import redirect, render

from accounts.access import allowed, can, can_anywhere
from ai_cloud import contracts, forms
from ai_cloud.access_rules import APPROVE_CONTRACT, OPEN_CONTRACT, PROPOSE_CONTRACT
from ai_cloud.models import ReleaseContract
from ai_cloud.views import PER_PAGE, staff_page
from services.access_rules import find
from services.pages import Step, run_step

MONTHS_SHOWN = 12


@staff_page(OPEN_CONTRACT)
def contract_list_view(request):
    rows = allowed(
        request.user, OPEN_CONTRACT, ReleaseContract.objects.select_related('deployment', 'release__package')
    )
    status, words = request.GET.get('status', ''), request.GET.get('q', '').strip()[:100]
    if status in ReleaseContract.Status.values:
        rows = rows.filter(status=status)
    else:
        status = ''
    if words:
        rows = rows.filter(
            Q(deployment__client_code__icontains=words) | Q(deployment__organization_name__icontains=words)
            | Q(release__package__code__icontains=words)
        )
    return render(request, 'ai_cloud/contracts.html', {
        'page_obj': Paginator(rows, PER_PAGE).get_page(request.GET.get('page')),
        'status': status,
        'q': words,
        'statuses': ReleaseContract.Status.choices,
        'filter_query': urlencode({'q': words, 'status': status}),
        'may_propose': can_anywhere(request.user, PROPOSE_CONTRACT),
        'gateway_is_on': settings.AI_GATEWAY_ENABLED,
    })


def _propose(request, _record, form, _target):
    contract = contracts.propose(**form.cleaned_data, by=request.user, request=request)
    messages.success(request, 'The contract is proposed. Another person has to approve it.')
    return redirect(contract)


@staff_page(PROPOSE_CONTRACT)
def contract_new_view(request):
    make_form, shown_again = partial(forms.ContractForm, person=request.user), {}
    if request.method == 'POST':
        response, shown_again = run_step(request, {'propose': Step(_propose, make_form)}, None, back=request.path)
        if response:
            return response
    return render(request, 'ai_cloud/contract_new.html', {'forms': shown_again, 'contract_form': make_form()})


def _approve(request, contract, _form, _target):
    contracts.approve(contract, by=request.user, request=request)
    return 'The contract is approved.'


def _refuse(request, contract, form, _target):
    contracts.refuse(contract, by=request.user, reason=form.evidence, request=request)
    return 'The proposal is refused.'


def _end(request, contract, form, _target):
    contracts.end(contract, by=request.user, reason=form.evidence, request=request)
    return 'The contract is ended. The next call is refused.'


STEPS = {
    'approve': Step(_approve), 'refuse': Step(_refuse, forms.ClosingForm), 'end': Step(_end, forms.ClosingForm),
}


@staff_page(OPEN_CONTRACT)
def contract_view(request, pk):
    rows = ReleaseContract.objects.select_related(
        'deployment', 'release__package__division', 'proposed_by', 'decided_by', 'ended_by'
    )
    contract = find(request, (OPEN_CONTRACT,), rows, pk=pk)
    shown_again = {}
    if request.method == 'POST':
        response, shown_again = run_step(request, STEPS, contract, back=contract.get_absolute_url())
        if response:
            return response
        contract = rows.get(pk=pk)
    calls = contract.calls.select_related('usage')
    return render(request, 'ai_cloud/contract.html', {
        'contract': contract,
        'months': contract.months.all()[:MONTHS_SHOWN],
        'page_obj': Paginator(calls, PER_PAGE).get_page(request.GET.get('page')),
        'may_approve': can(request.user, APPROVE_CONTRACT, contract),
        'may_close': can(request.user, PROPOSE_CONTRACT, contract),
        'closing_form': forms.ClosingForm(),
        'gateway_is_on': settings.AI_GATEWAY_ENABLED,
        'forms': shown_again,
    })
