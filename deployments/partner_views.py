"""
Private Partner Integration Hub inside /partner-portal/integrations/.

Gives authenticated hospital IT teams, health-tech app developers, and hardware OEMs
strictly tenant-scoped access to their licensed AI models, API keys, usage quotas,
downloadable signed offline license certificates, and private integration guides
(REST/JSON, HL7 FHIR R4, and offline Python/Edge hardware license verification),
while keeping /api/v1/docs/ completely hidden from the public internet.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import IntegerField, OuterRef, Subquery, Sum
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from deployments.billing import (
    PAYABLE_STATUSES,
    apply_discount_code,
    discount_key,
    initialize_invoice_paystack_checkout,
)
from deployments.licensing import get_license_public_key_hex
from deployments.limits import current_billing_month_start
from deployments.models import ClientDeployment, DeploymentInvoice, InferenceJob, ModelLicenseCertificate
from multition.addresses import main_url
from research.partner_views import _require_partner_portal, get_active_partner_grants
from payments import paystack as paystack_core
from payments.models import DiscountRedemption, PaymentCheckout

DEPLOYMENTS_PER_PAGE = 20
INVOICES_PER_PAGE = 20


def _get_partner_deployments(user):
    if user.is_superuser or user.has_workspace_permission('can_manage_research'):
        return ClientDeployment.objects.all()
    org_ids = list(get_active_partner_grants(user).values_list('organization_id', flat=True).distinct())
    return ClientDeployment.objects.filter(partner_organization_id__in=org_ids)


@login_required
def partner_integrations_view(request):
    _require_partner_portal(request)
    month_start = current_billing_month_start()
    month_usage = Coalesce(
        Subquery(
            InferenceJob.objects.filter(
                deployment_id=OuterRef('pk'),
                created_at__gte=month_start,
            )
            .exclude(status=InferenceJob.Status.FAILED)
            .order_by()
            .values('deployment_id')
            .annotate(total=Sum('billable_units'))
            .values('total')[:1],
            output_field=IntegerField(),
        ),
        0,
    )
    deployments_qs = (
        _get_partner_deployments(request.user)
        .annotate(month_usage=month_usage)
        .prefetch_related('licensed_packages__model_version', 'api_keys', 'licenses__package', 'devices')
        .order_by('-updated_at', 'pk')
    )
    page_obj = Paginator(deployments_qs, DEPLOYMENTS_PER_PAGE).get_page(request.GET.get('page'))
    return render(
        request,
        'partner_portal/integrations.html',
        {
            'deployments': page_obj,
            'page_obj': page_obj,
            'base_url': main_url(request, '/').rstrip('/'),
            'license_public_key': get_license_public_key_hex(),
        },
    )


@login_required
def partner_license_download_view(request, pk):
    _require_partner_portal(request)
    deployments = _get_partner_deployments(request.user)
    cert = get_object_or_404(
        ModelLicenseCertificate.objects.select_related('deployment', 'package'),
        pk=pk,
        deployment__in=deployments,
    )
    if not cert.can_be_downloaded:
        reason = 'was revoked' if cert.revoked_at else 'is being renewed. Ask Multition for the new file'
        messages.error(request, f'License {cert.license_key} {reason}.')
        return redirect('partner_portal:integrations')
    response = JsonResponse(cert.export_portable_bundle(), json_dumps_params={'indent': 2})
    response['Content-Disposition'] = f'attachment; filename="{cert.license_key}.json"'
    return response


@login_required
def partner_billing_view(request):
    """Tenant-scoped commercial billing ledger & Paystack settlement inside Partner Portal."""
    _require_partner_portal(request)
    deployments = _get_partner_deployments(request.user)
    invoices_qs = (
        DeploymentInvoice.objects.filter(deployment__in=deployments)
        .select_related('deployment')
        .prefetch_related('line_items')
        .order_by('-issued_at', '-created_at', 'pk')
    )
    page_obj = Paginator(invoices_qs, INVOICES_PER_PAGE).get_page(request.GET.get('page'))
    page_invoices = list(page_obj.object_list)
    page_obj.object_list = page_invoices
    applied = (
        {
            r.target_key: r
            for r in DiscountRedemption.objects.select_related('code').filter(
                target_key__in=[discount_key(inv) for inv in page_invoices]
            )
        }
        if page_invoices
        else {}
    )
    for inv in page_invoices:
        inv.discount = applied.get(discount_key(inv))
    return render(
        request,
        'partner_portal/billing.html',
        {
            'invoices': page_obj,
            'page_obj': page_obj,
        },
    )


@login_required
def partner_invoice_pay_view(request, pk):
    """Start a Paystack checkout for a tenant-scoped invoice (simulated only in local development)."""
    _require_partner_portal(request)
    deployments = _get_partner_deployments(request.user)
    invoice = get_object_or_404(
        DeploymentInvoice.objects.select_related('deployment'),
        pk=pk,
        deployment__in=deployments,
    )
    if request.method != 'POST':
        return redirect('partner_portal:billing')
    if invoice.status == DeploymentInvoice.Status.VOID:
        messages.error(request, f'Invoice {invoice.invoice_number} is void.')
        return redirect('partner_portal:billing')
    if invoice.status not in PAYABLE_STATUSES and invoice.status != DeploymentInvoice.Status.PAID:
        messages.error(request, f'Invoice {invoice.invoice_number} cannot be paid ({invoice.get_status_display()}).')
        return redirect('partner_portal:billing')

    callback_url = main_url(
        request, reverse('partner_portal:billing_verify', kwargs={'pk': invoice.pk})
    )
    checkout = initialize_invoice_paystack_checkout(
        invoice,
        payer_email=request.user.email,
        callback_url=callback_url,
    )
    mode = checkout.get('mode')
    if mode == 'live' and checkout.get('authorization_url'):
        return redirect(checkout['authorization_url'])
    if mode == 'sandbox':
        ok, msg = paystack_core.simulate_sandbox_success(
            checkout['reference'],
            invoice.total_currency_amount,
            invoice.currency,
            request=request,
        )
        (messages.success if ok else messages.error)(request, f'Local sandbox (no money moved): {msg}')
        return redirect('partner_portal:billing')
    if mode == 'already_paid':
        messages.info(request, f'Invoice {invoice.invoice_number} is already settled.')
        return redirect('partner_portal:billing')
    if mode == 'unavailable':
        messages.error(
            request,
            f'Online card payment is not available yet for invoice {invoice.invoice_number}. '
            'Please settle by bank transfer using the details on your invoice, or contact billing.',
        )
        return redirect('partner_portal:billing')
    messages.error(request, f'Unable to initialize Paystack checkout: {checkout.get("error", "unknown error")}')
    return redirect('partner_portal:billing')


@login_required
def partner_invoice_discount_view(request, pk):
    """Apply a discount code to a tenant-scoped unpaid invoice."""
    _require_partner_portal(request)
    invoice = get_object_or_404(
        DeploymentInvoice.objects.select_related('deployment'),
        pk=pk,
        deployment__in=_get_partner_deployments(request.user),
    )
    if request.method == 'POST':
        ok, msg = apply_discount_code(invoice, request.POST.get('discount_code', ''), payer_user=request.user, request=request)
        (messages.success if ok else messages.error)(request, msg)
    return redirect('partner_portal:billing')


@login_required
def partner_invoice_verify_view(request, pk):
    """Paystack return callback: settle only after server-to-server verification of the invoice's own reference."""
    _require_partner_portal(request)
    deployments = _get_partner_deployments(request.user)
    invoice = get_object_or_404(
        DeploymentInvoice.objects.select_related('deployment'),
        pk=pk,
        deployment__in=deployments,
    )
    reference = (request.GET.get('reference') or request.GET.get('trxref') or '').strip()
    if not reference or (
        reference != invoice.payment_reference
        and not PaymentCheckout.matches(flow='deployments', records=invoice.invoice_number, reference=reference)
    ):
        # Never accept an arbitrary reference: it must be a checkout we started for THIS invoice.
        messages.error(request, 'Payment reference does not match this invoice.')
        return redirect('partner_portal:billing')

    ok, msg = paystack_core.confirm_reference(reference, request=request)
    (messages.success if ok else messages.info)(request, msg)
    return redirect('partner_portal:billing')


@login_required
def partner_invoice_receipt_view(request, pk):
    """Tenant-scoped JSON invoice receipt with tamper-evident SHA-256 hash."""
    _require_partner_portal(request)
    deployments = _get_partner_deployments(request.user)
    invoice = get_object_or_404(
        DeploymentInvoice.objects.select_related('deployment').prefetch_related('line_items'),
        pk=pk,
        deployment__in=deployments,
    )
    response = JsonResponse(invoice.export_receipt_dict(), json_dumps_params={'indent': 2})
    response['Content-Disposition'] = f'attachment; filename="{invoice.invoice_number}.json"'
    return response

