"""Finance pages for fee rules, internship application fees and payments that need a person."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.access import can_anywhere
from accounts.permissions import require_workspace_permission
from payments import fee_rules
from payments.forms import FeeProposalForm
from payments.issues import issues_for, resolve
from publishing.access_rules import never_learns_who_paid
from payments.models import FeeRule, PaymentIssue

RULE_FILTERS = {'': 'All', 'proposed': 'Waiting for approval', 'in_use': 'In use', 'closed': 'Closed or declined'}


def _filter_rules(rules, choice: str):
    if choice == 'proposed':
        return rules.filter(status=FeeRule.Status.PROPOSED)
    in_use = FeeRule.objects.in_force().values('pk')
    if choice == 'in_use':
        return rules.filter(pk__in=in_use)
    if choice == 'closed':
        waiting = Q(ends_at__isnull=True) | Q(ends_at__gt=F('starts_at'))
        return rules.exclude(status=FeeRule.Status.PROPOSED).exclude(pk__in=in_use).exclude(
            waiting, status=FeeRule.Status.APPROVED, starts_at__gt=timezone.now()
        )
    return rules


def _say_error(request, error: ValidationError) -> None:
    for message in error.messages:
        messages.error(request, message)


@login_required
def fee_rules_view(request):
    """See, propose, approve and close fee rules. Division managers see and propose for their division."""
    finance = fee_rules.is_finance(request.user)
    if not finance and not can_anywhere(request.user, fee_rules.PROPOSE_FEES):
        raise PermissionDenied('You do not have permission to see the fees.')
    form = FeeProposalForm(person=request.user)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'propose':
            form = FeeProposalForm(request.POST, person=request.user)
            if form.is_valid():
                data = form.cleaned_data
                try:
                    fee_rules.propose(
                        request.user, kind=data['kind'], target=data['target'], amount=data['amount'],
                        currency=data['currency'], starts_at=data['starts_at'], ends_at=data['ends_at'],
                        note=data['note'], request=request,
                    )
                except ValidationError as error:
                    _say_error(request, error)
                else:
                    messages.success(request, 'Proposed. The fee counts once another person from finance approves it.')
                    return redirect('payments:fee_rules')
        else:
            rule = get_object_or_404(fee_rules.visible_rules(request.user), pk=_number(request.POST.get('rule')))
            try:
                if action == 'approve':
                    fee_rules.approve(rule, request.user, request=request)
                    messages.success(request, 'Approved.')
                elif action == 'decline':
                    fee_rules.decline(rule, request.user, request=request)
                    messages.success(request, 'Declined. Nothing changed.')
                elif action == 'close':
                    fee_rules.close(rule, request.user, reason=request.POST.get('reason', ''), request=request)
                    messages.success(request, 'Closed. Fees that were already charged keep their amount.')
            except ValidationError as error:
                _say_error(request, error)
            return redirect('payments:fee_rules')

    choice = request.GET.get('show', '')
    choice = choice if choice in RULE_FILTERS else ''
    page = Paginator(_filter_rules(fee_rules.visible_rules(request.user), choice), 25).get_page(request.GET.get('page'))
    for rule in page:
        own = fee_rules.same_person(rule.proposed_by, request.user)
        waiting = rule.status == FeeRule.Status.PROPOSED
        rule.can_approve = waiting and finance and not own
        rule.can_decline = waiting and (finance or own)
        rule.can_close = finance and rule.status == FeeRule.Status.APPROVED and not rule.is_over
    return render(
        request, 'payments/fee_rules.html',
        {'form': form, 'page_obj': page, 'show': choice, 'rule_filters': RULE_FILTERS, 'is_finance': finance},
    )


APPLICATION_FILTERS = {
    'waiting': 'To be settled',
    'refund': 'Refund due',
    'paid': 'Paid',
    'waived': 'Waived',
    'refunded': 'Refunded',
}


def _filter_application_fees(choice: str):
    from internships.models import InternshipApplication

    fee = InternshipApplication.FeeStatus
    Status = InternshipApplication.Status
    applications = InternshipApplication.objects.exclude(status=Status.DRAFT)
    if choice == 'waiting':
        # Those whose payment has to be checked come first.
        return (
            applications.filter(fee_status__in=(fee.UNPAID, fee.PENDING_VERIFICATION), fee_amount__gt=0)
            .exclude(status__in=(Status.WITHDRAWN, Status.REJECTED))
            .exclude(opportunity__status='cancelled')
            .order_by('fee_status', '-created_at')
        )
    if choice == 'refund':
        due = PaymentIssue.objects.filter(
            flow='internships', kind=PaymentIssue.Kind.REFUND_DUE, resolved_at__isnull=True
        )
        return applications.filter(application_number__in=due.values('record'), fee_status=fee.PAID)
    states = {'paid': fee.PAID, 'waived': fee.WAIVED, 'refunded': fee.REFUNDED}
    return applications.filter(fee_status=states[choice], fee_amount__gt=0)


@require_workspace_permission('can_access_finance', resource_type='finance')
def application_fees_view(request):
    """Internship application fees: confirm a bank transfer, waive with a reason, refund."""
    from internships.services import fees as application_fees

    choice = request.GET.get('show', '')
    choice = choice if choice in APPLICATION_FILTERS else 'waiting'
    if request.method == 'POST':
        application = get_object_or_404(
            _all_application_fees(), application_number=request.POST.get('application', '')
        )
        action = request.POST.get('action')
        try:
            if action == 'confirm':
                application_fees.confirm_outside_payment(
                    application, request.user, reference=request.POST.get('reference', ''), request=request
                )
                messages.success(request, f'Payment for {application.application_number} confirmed.')
            elif action == 'waive':
                application_fees.waive(
                    application, request.user, reason=request.POST.get('reason', ''), request=request
                )
                messages.success(request, f'Fee of {application.application_number} waived.')
            elif action == 'refund':
                outcome = application_fees.refund(
                    application, request.user, reason=request.POST.get('reason', ''), request=request
                )
                messages.success(request, f'Refund {outcome.refund_reference} issued. The applicant gets a message.')
        except ValidationError as error:
            _say_error(request, error)
        return redirect(f"{reverse('payments:application_fees')}?show={choice}")

    applications = _filter_application_fees(choice).select_related('opportunity', 'applicant', 'fee_verified_by')
    query = (request.GET.get('q') or '').strip()
    if query:
        applications = applications.filter(
            Q(application_number__icontains=query) | Q(email__icontains=query) | Q(payment_reference__icontains=query)
            | Q(full_legal_name__icontains=query)
        )
    page = Paginator(applications, 25).get_page(request.GET.get('page'))
    for application in page:
        application.is_own = fee_rules.same_person(application.applicant, request.user)
    return render(
        request, 'payments/application_fees.html',
        {'page_obj': page, 'show': choice, 'q': query, 'fee_filters': APPLICATION_FILTERS},
    )


def _all_application_fees():
    from internships.models import InternshipApplication

    return InternshipApplication.objects.exclude(status=InternshipApplication.Status.DRAFT)


def _number(raw) -> int:
    return int(raw) if (raw or '').isdigit() else 0


@require_workspace_permission('can_access_finance', resource_type='finance')
def payment_issues_view(request):
    """Payments the code did not settle alone. Closing one needs a note of what was done."""
    issues = issues_for(request.user).select_related('resolved_by')
    if request.method == 'POST':
        issue = get_object_or_404(issues, pk=_number(request.POST.get('issue')))
        try:
            resolve(issue, request.user, resolution=request.POST.get('resolution', ''), request=request)
            messages.success(request, 'Closed.')
        except ValidationError as error:
            _say_error(request, error)
        return redirect('payments:issues')
    closed = request.GET.get('show') == 'closed'
    page = Paginator(issues.filter(resolved_at__isnull=not closed), 25).get_page(request.GET.get('page'))
    return render(
        request,
        'payments/issues.html',
        {'page_obj': page, 'closed': closed, 'leaves_papers_out': never_learns_who_paid(request.user)},
    )
