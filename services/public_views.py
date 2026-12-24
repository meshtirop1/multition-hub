"""What a visitor sees: the services of a division, and the form to ask for one."""

from __future__ import annotations

import uuid

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from divisions.listing import render_module_list
from divisions.registry import Module
from divisions.services import contact_form_url, division_context, module_url, visible_modules
from publishing.services.rate_limit import check_rate_limit
from services.access_rules import DECIDE, ids_with
from services.forms import RequestForm
from services.limits import too_many_for_address
from services.models import ServiceOffering
from services.requests import send_request
from services.states import StepRefused
from website.seo import build_page_seo_bundle, build_webpage_schema

SENT = 'service_request_sent'


def offerings(request, division):
    """``/<division>/services/``, called through the division registry."""
    return render_module_list(
        request,
        division,
        Module.SERVICES,
        'services/public/list.html',
        records=ServiceOffering.objects.public().filter(division=division).select_related('division'),
        heading='Services',
        description=f'What you can ask {division.full_name} to do for you.',
        link=lambda offering: (offering.name, offering.get_absolute_url()),
    )


def request_start_view(request, division):
    """Where "Request a service" leads: straight to the form when there is only one service, else to the choice."""
    if Module.SERVICES not in visible_modules(division):
        return redirect(contact_form_url(division))
    found = list(ServiceOffering.objects.public().filter(division=division)[:2])
    if len(found) == 1:
        return redirect(f'{found[0].get_absolute_url()}#form')
    return redirect(module_url(division, Module.SERVICES))


def _organizations(user):
    from research.models import PartnerOrganization

    if not user.is_authenticated:
        return PartnerOrganization.objects.none()
    return PartnerOrganization.objects.filter(pk__in=ids_with(user, DECIDE, 'client'), is_active=True)


def offering_view(request, division, slug):
    """One service with its request form."""
    offering = get_object_or_404(
        ServiceOffering.objects.public().select_related('division'), division=division, slug=slug
    )
    if Module.SERVICES not in visible_modules(division):
        raise Http404
    organizations = _organizations(request.user)
    form = RequestForm(
        request.POST or None, offering=offering, organizations=organizations, initial={'submission_key': uuid.uuid4()}
    )
    if request.method == 'POST' and form.is_valid():
        response = _send(request, offering, form)
        if response:
            return response
    seo = build_page_seo_bundle(
        request,
        title=f'{offering.name} | {division.full_name}',
        description=' '.join(offering.summary.split())[:240],
        breadcrumbs=[
            (division.name, division.get_absolute_url()),
            ('Services', module_url(division, Module.SERVICES)),
            (offering.name, offering.get_absolute_url()),
        ],
        schemas=[build_webpage_schema(request, title=offering.name, description=offering.summary)],
    )
    return render(
        request,
        'services/public/offering.html',
        {**division_context(division), 'offering': offering, 'form': form, **seo},
    )


def _send(request, offering, form):
    """The answer after a valid form, or ``None`` when the form has to be shown again."""
    signed_in = form.organization is not None
    fits, _wait = check_rate_limit(request, scope='service-request', limit=10, window_seconds=3600)
    if not fits or (not signed_in and too_many_for_address(form.cleaned_data['contact_email'])):
        form.add_error(None, 'You have sent several requests in a short time. Please try again later.')
        return None
    try:
        service_request, _is_new = send_request(
            offering,
            submission_key=form.cleaned_data['submission_key'],
            details=form.details(request.user),
            user=request.user if request.user.is_authenticated else None,
            organization=form.organization,
            request=request,
        )
    except StepRefused as refusal:
        form.add_error(None, str(refusal))
        return None
    if signed_in:
        messages.success(request, f'Your request {service_request.reference} has been sent.')
        return redirect('partner_portal:service_request', pk=service_request.pk)
    request.session[SENT] = service_request.reference
    return redirect('service_pages:sent', division=offering.division)


def request_sent_view(request, division):
    reference = request.session.get(SENT)
    if not reference:
        return redirect(reverse('divisions:home', kwargs={'division': division}))
    response = render(
        request, 'services/public/sent.html', {**division_context(division), 'reference': reference}
    )
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response
