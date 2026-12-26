"""Certificates for many interns: choose, look at the preview, confirm, follow the progress, download."""

from __future__ import annotations

import uuid

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.formats import date_format

from accounts.audit import log_audit_event
from internships.certificate_forms import CertificateChoiceForm, CompletedInternsFilter
from internships.models import CertificateBatch, CertificateTemplate
from internships.permissions import is_ims_coordinator, require_ims_role
from internships.portal_views import _ims_nav_context
from internships.services import certificate_batches as service
from multition.certificates.archive import file_name, zip_response
from multition.certificates.batches import MAX_IN_ONE_BATCH
from multition.certificates.pages import batch_context, batch_id_from, report, retry

BASE = 'internships/base_portal.html'
may_issue = require_ims_role(is_ims_coordinator, 'Internship Coordinator or Administrator/Director access is required.')


@may_issue
def bulk_certificates_view(request):
    """The list to choose from. With a form it shows the preview, or starts the work once that is confirmed."""
    choice = CertificateChoiceForm(request.POST or None, initial={
        'template': CertificateTemplate.objects.filter(is_active=True).order_by('-is_default', 'name').first(),
    })
    if request.method == 'POST' and choice.is_valid():
        try:
            if request.POST.get('step') == 'confirm':
                return _start(request, choice.cleaned_data)
            return _preview(request, choice)
        except ValidationError as error:
            report(request, error)

    # On the first visit the list shows who still waits for a certificate.
    chosen_filter = CompletedInternsFilter(request.GET if request.GET else {'without_certificate': 'on'})
    interns = chosen_filter.apply(service.completed_interns())
    return render(request, 'internships/portal_bulk_certificates.html', {
        'filter': chosen_filter,
        'choice': choice,
        'people': [
            {
                'pk': person.pk,
                'name': person.intern.full_name or person.intern.email,
                'detail': f'{person.title}, {person.department.name}, {_completed_on(person)}',
                'warning': 'Has a valid certificate.' if person.has_certificate else '',
            }
            for person in interns[:MAX_IN_ONE_BATCH]
        ],
        'found': interns.count(),
        'most': MAX_IN_ONE_BATCH,
        'chosen': set(request.POST.getlist('chosen')),
        'batches': CertificateBatch.objects.select_related('created_by')[:10],
        **_ims_nav_context(request.user),
    })


def _completed_on(person) -> str:
    return f'completed {date_format(person.actual_end_date)}' if person.actual_end_date else 'no completion date'


def _preview(request, choice):
    data = choice.cleaned_data
    ready, left_out = service.split(
        service.chosen_interns(request.POST.getlist('chosen')), replace_valid=data['replace_valid'], by=request.user
    )
    return render(request, 'certificates/preview.html', {
        'base_template': BASE,
        'title': 'Check the list',
        'facts': [
            ('Certificate', dict(choice.fields['certificate_type'].choices)[data['certificate_type']]),
            ('Template', data['template'].name),
            ('People who have a valid certificate', 'Get a new one' if data['replace_valid'] else 'Are left out'),
        ],
        'ready': [
            {'name': person.intern.full_name, 'detail': f'{person.title}, {person.department.name}',
             'warning': 'The present certificate stops being valid.' if person.has_certificate else ''}
            for person in ready
        ],
        'left_out': [
            {'name': person.intern.full_name or person.intern.email, 'detail': person.title, 'warning': reason}
            for person, reason in left_out
        ],
        'hidden': [
            ('batch_id', uuid.uuid4()),
            ('certificate_type', data['certificate_type']),
            ('template', data['template'].pk),
            *([('replace_valid', 'on')] if data['replace_valid'] else []),
            *(('chosen', person.pk) for person in [*ready, *(person for person, _ in left_out)]),
        ],
        'back_url': reverse('internships:bulk_certificates'),
        **_ims_nav_context(request.user),
    })


def _start(request, data):
    batch = service.start_batch(
        batch_id_from(request, CertificateBatch), request.POST.getlist('chosen'), by=request.user, request=request, **data
    )
    return redirect('internships:certificate_batch', batch_id=batch.pk)


@may_issue
def certificate_batch_view(request, batch_id):
    batch = get_object_or_404(CertificateBatch.objects.select_related('template', 'created_by'), pk=batch_id)
    if request.method == 'POST':
        retry(request, lambda: service.try_again(batch, by=request.user))
        return redirect('internships:certificate_batch', batch_id=batch.pk)

    def person(item):
        number = item.certificate.certificate_number if item.certificate else ''
        return {
            'name': item.enrollment.intern.full_name or item.enrollment.intern.email,
            'detail': item.enrollment.title,
            'number': number,
            'state': item.certificate.get_status_display() if item.certificate and item.certificate.status != 'valid' else '',
            'pdf_url': reverse('internships:download_certificate_pdf', args=[number])
            if number and item.certificate.can_be_downloaded else '',
            'check_url': item.certificate.get_verification_url() if number else '',
        }

    items = batch.items.select_related('enrollment__intern', 'certificate').order_by('enrollment__intern__full_name', 'pk')
    return render(request, 'certificates/batch.html', {
        **batch_context(
            batch, items, person,
            title=batch.get_certificate_type_display(),
            facts=[
                ('Template', batch.template.name),
                ('Started by', batch.created_by.full_name or batch.created_by.email),
                ('Started', batch.created_at),
            ],
            zip_url=reverse('internships:certificate_batch_zip', args=[batch.pk]),
            back_url=reverse('internships:bulk_certificates'),
            base_template=BASE,
            may_try_again=batch.created_by_id == request.user.pk,
        ),
        **_ims_nav_context(request.user),
    })


@may_issue
def certificate_batch_zip_view(request, batch_id):
    """All PDF files of a batch that still count."""
    batch = get_object_or_404(CertificateBatch, pk=batch_id)
    certificates = list(service.valid_certificates(batch))
    log_audit_event(
        action='internships.certificate_batch.downloaded', resource_type='certificate_batch', resource_id=str(batch.pk),
        request=request, metadata={'files': len(certificates)},
    )
    return zip_response(f'certificates-{batch.created_at:%Y-%m-%d}.zip', (
        (
            file_name(certificate.recipient_full_name, certificate.certificate_number),
            lambda pdf=certificate.pdf_file: pdf.storage.open(pdf.name, 'rb'),
        )
        for certificate in certificates
    ))
