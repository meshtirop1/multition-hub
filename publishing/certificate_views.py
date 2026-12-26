"""Pages for the certificates of reviewers: the public check, the reviewer's own, and the pages for who issues them."""

from __future__ import annotations

import io
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode

from accounts.audit import get_client_ip, log_audit_event
from accounts.permissions import enforce, require_action
from multition.certificates.archive import file_name, zip_response
from multition.certificates.batches import MAX_IN_ONE_BATCH
from multition.certificates.checks import check_page, refuse_too_many
from multition.certificates.numbers import clean_number
from multition.certificates.pages import batch_context, batch_id_from, report, retry
from publishing.access_rules import ISSUE_CERTIFICATES
from publishing.certificate_forms import JournalYearForm, NamingForm, RevokeForm
from publishing.models import ReviewerCertificate, ReviewerCertificateBatch, ReviewerCertificateCheck
from publishing.permissions import get_or_create_author_profile
from publishing.portal_views import LOGIN_URL, _paginate, _portal_nav_context
from publishing.services import reviewer_certificates as service

BASE = 'publishing/base_portal.html'
REFUSED = 'You may not open the certificates of this journal and year.'


# ---------------------------------------------------------------------------
# For everybody
# ---------------------------------------------------------------------------


def verify_certificate_view(request):
    number = clean_number(request.GET.get('certificate_number'))
    if number:
        return redirect(check_page(number, 'publishing:verify_certificate_detail'))
    return _check_page(request)


def verify_certificate_detail_view(request, certificate_number: str):
    if refused := refuse_too_many(request):
        return refused
    number = clean_number(certificate_number)
    certificate = ReviewerCertificate.objects.select_related('reviewer__publishing_profile').filter(
        certificate_number=number
    ).first()
    ReviewerCertificateCheck.objects.create(
        certificate=certificate,
        queried_number=number,
        result_status=certificate.status if certificate else 'not_found',
        ip_address=get_client_ip(request),
    )
    return _check_page(request, number, certificate)


def _check_page(request, number: str = '', certificate=None):
    named = bool(certificate and certificate.reviewer_name) and getattr(
        getattr(certificate.reviewer, 'publishing_profile', None), 'named_on_certificates', True
    )
    request.robots = 'noindex, nofollow' if number else ''  # SeoHeadersMiddleware says the same in a header.
    return render(request, 'publishing/public_verify_certificate.html', {
        'number': number,
        'certificate': certificate,
        'name': certificate.reviewer_name if named else '',
        'reviews': service.number_of_reviews(certificate.review_count) if certificate else '',
        'page_seo': {
            'title': 'Check a reviewer certificate | Multition',
            'description': 'Check whether a certificate for a peer reviewer is real, with its number or its QR code.',
            'robots': request.robots,
        },
    })


# ---------------------------------------------------------------------------
# For the reviewer
# ---------------------------------------------------------------------------


@login_required(login_url=LOGIN_URL)
def my_certificates_view(request):
    """Own certificates, and the choice to be named on the check page."""
    profile = get_or_create_author_profile(request.user)
    if request.method == 'POST':
        form = NamingForm(request.POST, instance=profile)
        if form.is_valid():
            profile.save(update_fields=['named_on_certificates', 'updated_at'])
            messages.success(request, 'Saved.')
            return redirect('publishing:my_certificates')
    page_obj, pagination_query = _paginate(request, request.user.reviewer_certificates.all())
    return render(request, 'publishing/portal_my_certificates.html', {
        'form': NamingForm(instance=profile),
        'page_obj': page_obj,
        'pagination_query': pagination_query,
        **_portal_nav_context(request.user),
    })


@login_required(login_url=LOGIN_URL)
def certificate_pdf_view(request, certificate_id):
    """For the reviewer, and for who may issue certificates of this journal and year."""
    certificate = get_object_or_404(ReviewerCertificate.objects.select_related('journal'), pk=certificate_id)
    if certificate.reviewer_id != request.user.pk:
        _enforce_issuer(request, certificate, 'reviewer_certificate')
    if not certificate.can_be_printed:
        raise Http404('This certificate cannot be downloaded any more.')
    response = HttpResponse(service.pdf_of(certificate), content_type='application/pdf')
    name = file_name(certificate.reviewer_name, certificate.certificate_number)
    response['Content-Disposition'] = f'attachment; filename="{name}"'
    response['Cache-Control'] = 'private, no-store, max-age=0'
    return response


# ---------------------------------------------------------------------------
# For the editor-in-chief and the administrator
# ---------------------------------------------------------------------------

may_issue = require_action(
    ISSUE_CERTIFICATES, login_url=LOGIN_URL, message='You do not issue certificates for any journal.'
)


def _enforce_issuer(request, record, kind: str) -> None:
    enforce(request, ISSUE_CERTIFICATES, record, resource_type=kind, resource_id=str(record.pk), message=REFUSED)


def _list_address(journal, year: int) -> str:
    return f'{reverse("publishing:issue_certificates")}?{urlencode({"journal": journal.slug, "year": year})}'


@may_issue
def issue_certificates_view(request):
    """The reviewers of one journal and year. With a form it shows the preview, or starts the work once confirmed."""
    journals = service.journals_of(request.user)
    first = {'journal': journals.values_list('slug', flat=True).first(), 'year': service.years()[0]}
    sent = request.POST if request.method == 'POST' else request.GET
    choice = JournalYearForm(sent if 'journal' in sent else first, journals=journals)
    rows, problem = [], ''
    certificates = service.certificates_visible_to(request.user).none()
    if choice.is_valid():
        journal, year = choice.cleaned_data['journal'], choice.cleaned_data['year']
        if request.method == 'POST':
            try:
                if request.POST.get('step') == 'confirm':
                    return _start(request, journal, year)
                return _preview(request, journal, year)
            except ValidationError as error:
                report(request, error)
                return redirect(_list_address(journal, year))
        try:
            rows = service.reviewers_of(request.user, journal, year)
        except ValidationError as error:
            problem = ' '.join(error.messages)
        certificates = service.certificates_visible_to(request.user).filter(journal=journal, year=year)
    open_rows = [row for row in rows if not row['reason']]
    page_obj, pagination_query = _paginate(request, certificates.select_related('reviewer'))
    return render(request, 'publishing/portal_issue_certificates.html', {
        'choice': choice,
        'problem': problem,
        'people': [_line(row) for row in open_rows[:MAX_IN_ONE_BATCH]],
        'left_out': [_line(row) for row in rows if row['reason'] and row['person'].pk != request.user.pk],
        'found': len(open_rows),
        'most': MAX_IN_ONE_BATCH,
        # Usually everybody is thanked.
        'chosen': {str(row['person'].pk) for row in open_rows},
        'page_obj': page_obj,
        'pagination_query': pagination_query,
        **_portal_nav_context(request.user),
    })


def _line(row) -> dict:
    person = row['person']
    return {
        'pk': person.pk,
        'name': person.full_name or person.email,
        'detail': f'At least {service.number_of_reviews(row["count"])}',
        'warning': row['reason'],
    }


def _preview(request, journal, year: int):
    rows = service.chosen_reviewers(request.user, journal, year, request.POST.getlist('chosen'))
    return render(request, 'certificates/preview.html', {
        'base_template': BASE,
        'title': 'Check the list',
        'facts': [('Certificate', 'Certificate of Recognition'), ('Journal', journal.title), ('Year', year)],
        'ready': [_line(row) for row in rows if not row['reason']],
        'left_out': [_line(row) for row in rows if row['reason']],
        'hidden': [
            ('batch_id', uuid.uuid4()),
            ('journal', journal.slug),
            ('year', year),
            *(('chosen', row['person'].pk) for row in rows),
        ],
        'back_url': _list_address(journal, year),
        **_portal_nav_context(request.user),
    })


def _start(request, journal, year: int):
    batch = service.start_batch(
        batch_id_from(request, ReviewerCertificateBatch), request.POST.getlist('chosen'),
        journal=journal, year=year, by=request.user, request=request,
    )
    return redirect('publishing:certificate_batch', batch_id=batch.pk)


@may_issue
def certificate_batch_view(request, batch_id):
    batch = get_object_or_404(ReviewerCertificateBatch.objects.select_related('journal', 'created_by'), pk=batch_id)
    _enforce_issuer(request, batch, 'reviewer_certificate_batch')
    if request.method == 'POST':
        retry(request, lambda: service.try_again(batch, by=request.user))
        return redirect('publishing:certificate_batch', batch_id=batch.pk)

    def person(item):
        certificate = item.certificate
        return {
            'name': item.reviewer.full_name or item.reviewer.email,
            'detail': f'At least {service.number_of_reviews(certificate.review_count)}' if certificate else '',
            'number': certificate.certificate_number if certificate else '',
            'state': 'Revoked' if certificate and certificate.status == ReviewerCertificate.Status.REVOKED else '',
            'pdf_url': reverse('publishing:certificate_pdf', args=[certificate.pk])
            if certificate and certificate.can_be_printed else '',
            'check_url': reverse('publishing:certificate_manage', args=[certificate.pk]) if certificate else '',
        }

    return render(request, 'certificates/batch.html', {
        **batch_context(
            batch, batch.items.select_related('reviewer', 'certificate').order_by('reviewer__full_name', 'pk'), person,
            title='Certificates of Recognition',
            facts=[
                ('Journal', batch.journal.title),
                ('Year', batch.year),
                ('Started by', batch.created_by.full_name or batch.created_by.email),
                ('Started', batch.created_at),
            ],
            zip_url=reverse('publishing:certificate_batch_zip', args=[batch.pk]),
            back_url=_list_address(batch.journal, batch.year),
            base_template=BASE,
            may_try_again=batch.created_by_id == request.user.pk,
        ),
        **_portal_nav_context(request.user),
    })


@may_issue
def certificate_batch_zip_view(request, batch_id):
    """All certificates of a batch that still count. Each one is drawn when its turn comes."""
    batch = get_object_or_404(ReviewerCertificateBatch.objects.select_related('journal'), pk=batch_id)
    _enforce_issuer(request, batch, 'reviewer_certificate_batch')
    certificates = [
        certificate for certificate in ReviewerCertificate.objects.filter(batch_item__batch=batch).order_by('reviewer_name')
        if certificate.can_be_printed and certificate.reviewer_id != request.user.pk
    ]
    brand = batch.journal.active_brand_template
    log_audit_event(
        action='publishing.reviewer_certificate_batch.downloaded', resource_type='reviewer_certificate_batch',
        resource_id=str(batch.pk), request=request,
        # Without the number of files. It is lower when a reviewer of this list downloads it.
        metadata={'journal': batch.journal.code, 'year': batch.year},
    )
    return zip_response(f'reviewers-{batch.journal.slug}-{batch.year}.zip', (
        (
            file_name(certificate.reviewer_name, certificate.certificate_number),
            lambda certificate=certificate: io.BytesIO(service.pdf_of(certificate, brand=brand)),
        )
        for certificate in certificates
    ))


@may_issue
def certificate_manage_view(request, certificate_id):
    """One certificate, for who may issue: look at it and revoke it."""
    certificate = get_object_or_404(
        ReviewerCertificate.objects.select_related('journal', 'reviewer', 'issued_by', 'revoked_by'), pk=certificate_id
    )
    _enforce_issuer(request, certificate, 'reviewer_certificate')
    form = RevokeForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        try:
            service.revoke(certificate, reason=form.cleaned_data['reason'], by=request.user, request=request)
            messages.success(request, 'The certificate is revoked. The reviewer is told.')
        except ValidationError as error:
            report(request, error)
        return redirect('publishing:certificate_manage', certificate_id=certificate.pk)
    return render(request, 'publishing/portal_certificate.html', {
        'certificate': certificate,
        'reviews': service.number_of_reviews(certificate.review_count),
        'form': form,
        'back_url': _list_address(certificate.journal, certificate.year),
        **_portal_nav_context(request.user),
    })
