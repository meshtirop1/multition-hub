"""Transactional workflows, notifications, file validation, fee webhook, and CSV/XLSX/PDF exports for IMS."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import logging
import os
import zipfile
from decimal import Decimal
from xml.sax.saxutils import escape as xml_escape

logger = logging.getLogger(__name__)

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from accounts.audit import log_audit_event
from internships.models import (
    CertificateTemplate,
    InternshipApplication,
    InternshipCategory,
    InternshipEnrollment,
    InternshipNotification,
    InternshipOffer,
    InternshipOpportunity,
    IssuedCertificate,
    OnboardingRecord,
    OnboardingRequirement,
    SubmissionVersion,
)
from internships.permissions import get_or_create_ims_profile
from internships.services.documents_pdf import build_certificate_pdf_bytes, build_offer_letter_pdf_bytes
from multition.addresses import main_url
from multition.certificates.drawing import can_print
from multition.csv_cells import safe_cell
from multition.plain_text import without_control_characters
from multition.uploads import check_upload
from payments import discounts

ALLOWED_APPLICATION_EXTENSIONS = {'.pdf', '.doc', '.docx', '.png', '.jpg', '.jpeg'}
ALLOWED_SUBMISSION_EXTENSIONS = {
    '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.csv', '.ppt', '.pptx',
    '.png', '.jpg', '.jpeg', '.webp', '.svg', '.zip', '.tar', '.gz',
    '.py', '.ipynb', '.md', '.txt', '.json', '.fig',
}
FORBIDDEN_EXTENSIONS = {'.exe', '.bat', '.cmd', '.sh', '.ps1', '.dll', '.msi', '.php', '.jsp', '.html', '.htm', '.js'}
MAX_UPLOAD_SIZE_BYTES = 25 * 1024 * 1024  # 25 MB


UNWITHDRAWABLE_APPLICATION_STATUSES = frozenset({
    InternshipApplication.Status.DRAFT,
    InternshipApplication.Status.ACCEPTED,
    InternshipApplication.Status.REJECTED,
    InternshipApplication.Status.WITHDRAWN,
})


def can_withdraw_application(application: InternshipApplication) -> bool:
    """Whether an applicant may withdraw this application in its current status."""
    return application.status not in UNWITHDRAWABLE_APPLICATION_STATUSES


def withdraw_application(application: InternshipApplication, *, actor, request=None) -> bool:
    """Withdraw an application after checking its current status on the locked row."""
    with transaction.atomic():
        # Fresh and locked, so a concurrent decision or payment is not overwritten.
        locked = InternshipApplication.objects.select_for_update().get(pk=application.pk)
        if locked.applicant_id != actor.pk:
            raise PermissionDenied('Only the applicant can withdraw this application.')
        if not can_withdraw_application(locked):
            return False
        locked.status = InternshipApplication.Status.WITHDRAWN
        locked.save(update_fields=['status', 'updated_at'])
        if locked.fee_status == InternshipApplication.FeeStatus.UNPAID:
            from internships.services.payments import discount_key

            discounts.release(discount_key(locked), actor=actor, request=request)
        log_audit_event(
            action='internships.application.withdrawn',
            resource_type='internship_application',
            resource_id=locked.application_number,
            actor=actor,
            request=request,
        )
    application.refresh_from_db(fields=['status', 'updated_at'])
    return True


def validate_ims_upload(uploaded_file, *, allowed_extensions: set[str] | None = None, max_bytes: int = MAX_UPLOAD_SIZE_BYTES):
    if not uploaded_file:
        return
    name = getattr(uploaded_file, 'name', '') or ''
    ext = os.path.splitext(name)[1].lower()
    if ext in FORBIDDEN_EXTENSIONS:
        raise ValidationError(f'File type "{ext}" is blocked for security reasons.')
    check_upload(uploaded_file, allowed_extensions or ALLOWED_SUBMISSION_EXTENSIONS, max_bytes)


def notify_ims_user(
    *,
    recipient,
    event_type: str,
    subject: str,
    body: str,
    target_url: str = '',
    dedup_key: str = '',
):
    """Create an in-platform IMS notification and send email if user preferences allow, deduplicating when keyed."""
    if not recipient:
        return None
    if dedup_key and InternshipNotification.objects.filter(recipient=recipient, dedup_key=dedup_key).exists():
        return None
    notif = InternshipNotification.objects.create(
        recipient=recipient,
        event_type=event_type,
        subject=subject[:220],
        body=body,
        target_url=target_url[:300],
        dedup_key=dedup_key[:140],
    )
    profile = getattr(recipient, 'internship_profile', None)
    if (profile is None or profile.email_notifications_enabled) and getattr(recipient, 'email', ''):
        try:
            send_mail(
                subject=f'[Multition Internships] {subject[:180]}',
                message=body,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[recipient.email],
                fail_silently=False,
            )
        except Exception as exc:
            logger.warning('IMS notification email failed for %s: %s', recipient.email, exc)
    return notif


def compute_weighted_score(criteria_scores: list[dict]) -> Decimal:
    """Compute weighted percentage (0-100) from [{"criterion": ..., "weight": w, "score": s}]."""
    total_weight = Decimal('0')
    weighted_sum = Decimal('0')
    for row in criteria_scores:
        w = Decimal(str(row.get('weight', 0) or 0))
        s = Decimal(str(row.get('score', 0) or 0))
        if w > 0:
            total_weight += w
            weighted_sum += w * s
    if total_weight <= 0:
        return Decimal('0.00')
    return round(weighted_sum / total_weight, 2)


@transaction.atomic
def issue_internship_offer(
    *,
    application: InternshipApplication,
    department,
    supervisor,
    work_arrangement: str,
    start_date,
    end_date,
    compensation_summary: str,
    terms_and_conditions: str,
    acceptance_deadline,
    issued_by,
    request=None,
) -> InternshipOffer:
    if not application.is_received:
        raise ValidationError('This application was not received yet.')
    if application.opportunity.status == InternshipOpportunity.Status.CANCELLED:
        raise ValidationError('This position was cancelled, so no offer can be made.')
    offer, _ = InternshipOffer.objects.update_or_create(
        application=application,
        defaults={
            'department': department,
            'supervisor': supervisor,
            'work_arrangement': work_arrangement,
            'start_date': start_date,
            'end_date': end_date,
            'compensation_summary': compensation_summary,
            'terms_and_conditions': terms_and_conditions,
            'acceptance_deadline': acceptance_deadline,
            'status': InternshipOffer.Status.ISSUED,
            'issued_by': issued_by,
        },
    )
    pdf_bytes = build_offer_letter_pdf_bytes(offer)
    offer.offer_pdf_file.save(f'{offer.offer_number}.pdf', ContentFile(pdf_bytes), save=True)

    application.status = InternshipApplication.Status.ACCEPTED
    application.save(update_fields=['status', 'updated_at'])

    log_audit_event(
        action='internships.offer.issued',
        resource_type='internship_offer',
        resource_id=offer.offer_number,
        actor=issued_by,
        request=request,
        metadata={'application': application.application_number, 'department': department.code},
    )
    notify_ims_user(
        recipient=application.applicant,
        event_type='offer_issued',
        subject=f'Internship Offer Issued: {application.opportunity.title}',
        body=(
            f'Congratulations {application.full_legal_name}! You have received formal internship offer '
            f'{offer.offer_number} for {application.opportunity.title}. Please log in to accept or decline before '
            f'{offer.acceptance_deadline:%d %B %Y}.'
        ),
        target_url=f'/internships/portal/applicant/applications/{application.application_number}/',
        dedup_key=f'offer_issued:{offer.offer_number}',
    )
    return offer


@transaction.atomic
def accept_internship_offer(*, offer: InternshipOffer, actor, request=None) -> InternshipEnrollment:
    """Convert an accepted applicant into an active InternshipEnrollment on the SAME User account."""
    if offer.status != InternshipOffer.Status.ISSUED:
        raise ValidationError('This offer is no longer open for acceptance.')
    if offer.application.opportunity.status == InternshipOpportunity.Status.CANCELLED:
        raise ValidationError('This position was cancelled, so the offer cannot be accepted.')
    if offer.acceptance_deadline and timezone.localdate() > offer.acceptance_deadline:
        offer.status = InternshipOffer.Status.EXPIRED
        offer.save(update_fields=['status'])
        raise ValidationError('This offer acceptance deadline has passed.')

    offer.status = InternshipOffer.Status.ACCEPTED
    offer.responded_at = timezone.now()
    offer.save(update_fields=['status', 'responded_at'])

    app = offer.application
    app.status = InternshipApplication.Status.ACCEPTED
    app.save(update_fields=['status', 'updated_at'])

    opp = app.opportunity
    prog = opp.program
    # Attendance is NOT forced on pure project-based internships (Section 13)
    attendance_on = bool(prog and prog.attendance_required and opp.category != InternshipCategory.PROJECT_BASED)
    learning_on = True if not prog else bool(prog.learning_module_enabled)

    enrollment, created = InternshipEnrollment.objects.get_or_create(
        application=app,
        defaults={
            'intern': app.applicant,
            'opportunity': opp,
            'program': prog,
            'title': opp.title,
            'department': offer.department,
            'supervisor': offer.supervisor or opp.default_supervisor,
            'category': opp.category,
            'status': InternshipEnrollment.Status.ONBOARDING,
            'start_date': offer.start_date or timezone.localdate(),
            'expected_end_date': offer.end_date or opp.expected_end_date,
            'agreement_version_accepted': offer.agreement_version,
            'attendance_enabled': attendance_on,
            'learning_enabled': learning_on,
        },
    )

    # Ensure profile exists on the SAME existing User account (no duplicate user account!)
    profile = get_or_create_ims_profile(app.applicant)
    if not profile.phone and app.phone:
        profile.phone = app.phone
    if not profile.country and app.country:
        profile.country = app.country
    if not profile.institution and app.institution:
        profile.institution = app.institution
    if not profile.course_specialization and app.course_specialization:
        profile.course_specialization = app.course_specialization
    if not profile.skills_csv and app.technical_skills:
        profile.skills_csv = app.technical_skills[:400]
    profile.save()

    # Seed per-enrollment onboarding checklist from active global + program requirements
    reqs = OnboardingRequirement.objects.filter(is_active=True).filter(
        Q(program__isnull=True) | Q(program=prog)
    )
    for req in reqs:
        OnboardingRecord.objects.get_or_create(enrollment=enrollment, requirement=req)

    if enrollment.is_onboarding_complete:
        enrollment.status = InternshipEnrollment.Status.ACTIVE
        enrollment.save(update_fields=['status', 'updated_at'])

    log_audit_event(
        action='internships.offer.accepted',
        resource_type='internship_enrollment',
        resource_id=enrollment.reference_number,
        actor=actor,
        request=request,
        metadata={
            'offer_number': offer.offer_number,
            'agreement_version': offer.agreement_version,
            'user_id': str(app.applicant_id),
        },
    )
    if enrollment.supervisor:
        notify_ims_user(
            recipient=enrollment.supervisor,
            event_type='offer_accepted',
            subject=f'New Intern Accepted Offer: {app.full_legal_name}',
            body=(
                f'{app.full_legal_name} accepted offer {offer.offer_number} for {enrollment.title} '
                f'(Enrollment {enrollment.reference_number}). Onboarding checklist is now active.'
            ),
            target_url=f'/internships/portal/supervisor/intern/{enrollment.reference_number}/',
            dedup_key=f'offer_accepted:{enrollment.reference_number}',
        )
    return enrollment


@transaction.atomic
def approve_internship_completion(
    *,
    enrollment: InternshipEnrollment,
    approver,
    notes: str = '',
    move_to_alumni: bool = True,
    request=None,
) -> InternshipEnrollment:
    """Strictly enforce Section 17 completion requirements before approving completion and alumni transition."""
    readiness = enrollment.evaluate_completion_readiness()
    if not readiness['all_met']:
        unmet = [item['label'] for item in readiness['items'] if not item['passed']]
        raise ValidationError(
            'Completion requirements are not yet satisfied: ' + '; '.join(unmet)
        )

    now = timezone.now()
    enrollment.completion_approved_by = approver
    enrollment.completion_approved_at = now
    enrollment.completion_approval_notes = notes
    enrollment.actual_end_date = timezone.localdate()
    enrollment.status = (
        InternshipEnrollment.Status.ALUMNI if move_to_alumni else InternshipEnrollment.Status.COMPLETED
    )
    enrollment.save()

    profile = get_or_create_ims_profile(enrollment.intern)
    profile.is_alumni = True
    if not profile.alumni_since:
        profile.alumni_since = timezone.localdate()
    profile.save(update_fields=['is_alumni', 'alumni_since', 'updated_at'])

    log_audit_event(
        action='internships.completion.approved',
        resource_type='internship_enrollment',
        resource_id=enrollment.reference_number,
        actor=approver,
        request=request,
        metadata={'status': enrollment.status, 'notes': notes[:200]},
    )
    notify_ims_user(
        recipient=enrollment.intern,
        event_type='completion_approved',
        subject=f'Internship Completion Approved: {enrollment.title}',
        body=(
            f'Congratulations! Your completion of {enrollment.title} ({enrollment.reference_number}) '
            'has been formally approved. Your official certificate can now be issued and verified online.'
        ),
        target_url='/internships/portal/intern/',
        dedup_key=f'completion_approved:{enrollment.reference_number}',
    )
    return enrollment


def why_no_certificate(intern, *, issuer) -> str:
    """Why this person gets no certificate from this issuer, or nothing."""
    if intern.pk == issuer.pk:
        return 'This is you. Somebody else must issue your certificate.'
    if not intern.is_active:
        return 'The account is closed.'
    if not intern.full_name.strip():
        return 'There is no name in the account.'
    if not can_print(intern.full_name):
        return 'The name has letters that we cannot print.'
    return ''


@transaction.atomic
def issue_official_certificate(
    *,
    enrollment: InternshipEnrollment,
    issued_by,
    certificate_type: str = IssuedCertificate.CertificateType.COMPLETION,
    template: CertificateTemplate | None = None,
    custom_title: str = '',
    base_url: str = 'https://multition.com',
    request=None,
    replace_valid: bool = True,
) -> IssuedCertificate:
    """
    Authorize and generate an official A4 landscape branded PDF certificate with dual signatures and QR verification.

    With ``replace_valid`` a valid certificate is superseded by the new one. Without it, the second one is refused.
    """
    # Two people who issue at the same moment take turns, so nobody ends up with two valid certificates.
    enrollment = InternshipEnrollment.objects.select_for_update().get(pk=enrollment.pk)
    if enrollment.status not in {InternshipEnrollment.Status.COMPLETED, InternshipEnrollment.Status.ALUMNI} or not enrollment.completion_approved_at:
        raise ValidationError(
            'Certificates may only be issued after formal internship evaluation and completion approval.'
        )
    if certificate_type not in IssuedCertificate.CertificateType.values:
        raise ValidationError('Choose a type of certificate from the list.')
    if template and not template.is_active:
        raise ValidationError(f'The template "{template.name}" is not in use any more. Choose another one.')
    if reason := why_no_certificate(enrollment.intern, issuer=issued_by):
        raise ValidationError(reason)
    title = custom_title.strip() or without_control_characters(enrollment.title)
    if not can_print(title):
        raise ValidationError('The title has letters that we cannot print.')

    tpl = template or CertificateTemplate.objects.filter(is_active=True, is_default=True).first()
    if not tpl:
        tpl, _ = CertificateTemplate.objects.get_or_create(
            name='Multition Official A4 Landscape Certificate',
            defaults={'is_default': True, 'is_active': True},
        )

    # Mark any previous valid certificates for this enrollment as superseded on reissuance
    prev_qs = IssuedCertificate.objects.filter(enrollment=enrollment, status=IssuedCertificate.Status.VALID)
    next_version = (IssuedCertificate.objects.filter(enrollment=enrollment).count()) + 1
    if prev_qs.exists():
        if not replace_valid:
            raise ValidationError('Has a valid certificate already.')
        prev_qs.update(status=IssuedCertificate.Status.SUPERSEDED)

    sup_user = enrollment.supervisor
    sup_profile = getattr(sup_user, 'internship_profile', None) if sup_user else None
    supervisor_name = (sup_user.full_name or sup_user.email) if sup_user else 'Assigned Internship Supervisor'
    supervisor_title = (sup_profile.job_title if sup_profile and sup_profile.job_title else tpl.default_supervisor_title)

    cert = IssuedCertificate.objects.create(
        enrollment=enrollment,
        template=tpl,
        certificate_type=certificate_type,
        version_number=next_version,
        recipient_full_name=enrollment.intern.full_name.strip(),
        internship_or_project_title=title,
        department_name=enrollment.department.name,
        start_date=enrollment.start_date,
        completion_date=enrollment.actual_end_date or timezone.localdate(),
        supervisor_name=supervisor_name,
        supervisor_title=supervisor_title,
        director_name=tpl.director_name,
        director_title=tpl.director_title,
        status=IssuedCertificate.Status.VALID,
        issued_by=issued_by,
    )

    verify_path = cert.get_verification_url()
    if request is not None:
        verify_abs = main_url(request, verify_path)
    else:
        verify_abs = f'{base_url.rstrip("/")}{verify_path}'

    pdf_bytes, sha256_hex = build_certificate_pdf_bytes(cert, verify_abs)
    cert.pdf_sha256 = sha256_hex
    cert.pdf_file.save(f'{cert.certificate_number}_v{cert.version_number}.pdf', ContentFile(pdf_bytes), save=True)

    log_audit_event(
        action='internships.certificate.issued',
        resource_type='issued_certificate',
        resource_id=cert.certificate_number,
        actor=issued_by,
        request=request,
        metadata={
            'enrollment': enrollment.reference_number,
            'type': cert.certificate_type,
            'version': cert.version_number,
            'sha256': sha256_hex[:16],
        },
    )
    # Once it is saved, so nobody reads about a certificate that was not issued after all.
    transaction.on_commit(lambda: notify_ims_user(
        recipient=enrollment.intern,
        event_type='certificate_issued',
        subject=f'Official Certificate Issued: {cert.certificate_number}',
        body=(
            f'Your {cert.get_certificate_type_display()} ({cert.certificate_number}) has been issued. '
            f'Download your A4 landscape PDF from your portal or verify online at {verify_abs}.'
        ),
        target_url=verify_path,
        dedup_key=f'cert_issued:{cert.certificate_number}',
    ), robust=True)
    return cert


@transaction.atomic
def revoke_certificate(*, certificate: IssuedCertificate, actor, reason: str, request=None) -> IssuedCertificate:
    if not (reason or '').strip():
        raise ValidationError('A clear reason is required to revoke an issued certificate.')
    certificate = IssuedCertificate.objects.select_for_update().get(pk=certificate.pk)
    if certificate.enrollment.intern_id == actor.pk:
        raise ValidationError('This is your certificate. Somebody else must revoke it.')
    if certificate.status != IssuedCertificate.Status.VALID:
        raise ValidationError('This certificate is not valid any more, so there is nothing to revoke.')
    certificate.status = IssuedCertificate.Status.REVOKED
    certificate.revocation_reason = reason.strip()
    certificate.revoked_by = actor
    certificate.revoked_at = timezone.now()
    certificate.save(update_fields=['status', 'revocation_reason', 'revoked_by', 'revoked_at'])

    log_audit_event(
        action='internships.certificate.revoked',
        resource_type='issued_certificate',
        resource_id=certificate.certificate_number,
        actor=actor,
        request=request,
        metadata={'reason': certificate.revocation_reason[:200]},
    )
    return certificate


def verify_and_record_application_fee_webhook(raw_body: bytes, signature_header: str) -> dict:
    """Verify HMAC-SHA256 webhook for an internship application fee and update idempotently."""
    secret = getattr(settings, 'IMS_FEE_WEBHOOK_SECRET', '') or os.environ.get('IMS_FEE_WEBHOOK_SECRET', '')
    if not secret:
        return {'ok': False, 'status_code': 503, 'error': 'IMS_FEE_WEBHOOK_SECRET is not configured.'}

    expected = hmac.new(secret.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()
    provided = (signature_header or '').strip()
    if provided.startswith('sha256='):
        provided = provided[7:]
    if not provided or not hmac.compare_digest(expected, provided):
        return {'ok': False, 'status_code': 403, 'error': 'Invalid HMAC-SHA256 webhook signature.'}

    try:
        payload = json.loads(raw_body.decode('utf-8'))
    except Exception:
        return {'ok': False, 'status_code': 400, 'error': 'Malformed JSON payload.'}

    from internships.services import fees

    event_id = str(payload.get('event_id') or '').strip()
    app_number = str(payload.get('application_number') or '').strip()
    event_type = str(payload.get('event_type') or 'payment.succeeded').strip().lower()
    payment_ref = str(payload.get('payment_reference') or event_id).strip()
    payment_method = str(payload.get('payment_method') or 'Online Gateway').strip()

    if not event_id or not app_number:
        return {'ok': False, 'status_code': 400, 'error': 'event_id and application_number are required.'}

    paid_events = {'payment.succeeded', 'paid', 'completed'}
    refund_events = {'payment.refunded', 'refunded'}
    if event_type not in paid_events | refund_events:
        return {'ok': False, 'status_code': 400, 'error': f'Unsupported event_type: {event_type}'}

    with transaction.atomic():
        app = (
            InternshipApplication.objects.select_for_update(of=('self',))
            .select_related('opportunity', 'applicant')
            .filter(application_number=app_number)
            .first()
        )
        if InternshipApplication.objects.filter(fee_webhook_event_id=event_id).exists():
            return {'ok': True, 'status_code': 200, 'duplicate': True, 'application_number': app_number}
        if not app:
            return {'ok': False, 'status_code': 404, 'error': f'Application {app_number} not found.'}
        if event_type in paid_events:
            error = _apply_webhook_payment(app, payload, payment_ref, payment_method)
        else:
            error = _apply_webhook_refund(app, payload, event_id)
        if error:
            return error
        app.fee_webhook_event_id = event_id[:120]
        app.save()
        log_audit_event(
            action='internships.fee.webhook_recorded',
            resource_type='internship_application',
            resource_id=app.application_number,
            metadata={'event_id': event_id, 'event_type': event_type, 'fee_status': app.fee_status},
        )
        fees.after_settlement(app)

    if app.fee_status == InternshipApplication.FeeStatus.PAID:
        from internships.services.payments import send_application_fee_receipt

        send_application_fee_receipt(app)
    return {'ok': True, 'status_code': 200, 'duplicate': False, 'application_number': app.application_number, 'fee_status': app.fee_status}


def _apply_webhook_payment(app: InternshipApplication, payload: dict, reference: str, method: str) -> dict | None:
    """Change the locked application. Returns the answer when the payment does not settle the fee."""
    from payments.issues import Kind, record_issue

    try:
        paid = None if payload.get('amount') is None else Decimal(str(payload['amount']))
        if paid is not None and not paid.is_finite():
            raise ArithmeticError
    except ArithmeticError:
        return {'ok': False, 'status_code': 400, 'error': 'Malformed amount.'}
    currency = str(payload.get('currency') or '').upper()

    def refuse(kind: str, status_code: int, detail: str, error: str) -> dict:
        record_issue(
            flow='internships', kind=kind, record=app.application_number, reference=reference,
            amount=None if paid is None else paid.quantize(Decimal('0.01')), currency=currency, detail=detail,
        )
        return {'ok': False, 'status_code': status_code, 'error': error}

    if not app.accepts_payment:
        if app.fee_status == InternshipApplication.FeeStatus.PAID:
            if app.payment_reference != reference:
                refuse(Kind.DUPLICATE, 409, f'Already paid with {app.payment_reference}. Refund this payment.', '')
            return {'ok': True, 'status_code': 200, 'duplicate': True, 'application_number': app.application_number}
        if (
            app.fee_status == InternshipApplication.FeeStatus.REFUNDED
            and reference
            and app.payment_reference
            and app.payment_reference == reference[:140]
        ):
            return {'ok': True, 'status_code': 200, 'duplicate': True, 'application_number': app.application_number}
        return refuse(
            Kind.LATE, 409, 'The payment arrived when nothing was due any more. Refund it.',
            f'Application fee is {app.fee_status} and cannot be marked paid.',
        )
    # The amount must cover what is owed.
    if currency and currency != app.fee_currency.upper():
        error = f'Currency mismatch: expected {app.fee_currency}.'
        return refuse(Kind.MISMATCH, 400, f'{error} The fee stays open.', error)
    if paid is None:
        return refuse(
            Kind.MISMATCH, 400, 'The message does not say how much was paid. The fee stays open.', 'The amount is missing.'
        )
    if paid < app.fee_amount:
        error = f'Amount mismatch: expected {app.fee_amount}, got {paid}.'
        return refuse(Kind.MISMATCH, 400, f'{error} The fee stays open.', error)
    if paid > app.fee_amount:
        refuse(Kind.OVERPAID, 200, f'Expected {app.fee_amount}, got {paid}. Refund the difference.', '')
    app.fee_status = InternshipApplication.FeeStatus.PAID
    app.paid_at = timezone.now()
    app.payment_reference = reference[:140]
    app.payment_method = method[:64]
    app.paid_amount, app.paid_currency, app.exchange_rate = paid, app.fee_currency, Decimal('1')
    return None


def _apply_webhook_refund(app: InternshipApplication, payload: dict, event_id: str) -> dict | None:
    from internships.services.payments import as_fee
    from payments.issues import close_refund_due
    from payments.settlement import why_not_refunded

    if app.fee_status != InternshipApplication.FeeStatus.PAID:
        return {'ok': False, 'status_code': 409, 'error': f'Application fee is {app.fee_status}; only paid fees can be refunded.'}
    if why := why_not_refunded(
        as_fee(app), reference=str(payload.get('payment_reference') or '').strip()[:140], event_id=event_id,
        amount=payload.get('amount'), currency=str(payload.get('currency') or ''),
    ):
        return {'ok': False, 'status_code': 409, 'error': why}
    app.fee_status = InternshipApplication.FeeStatus.REFUNDED
    close_refund_due(
        flow='internships', record=app.application_number, reference=app.payment_reference, resolution='Refunded.'
    )
    return None


# =============================================================================
# ADMIN REPORTING EXPORTS (CSV, Pure-Python OOXML XLSX, Branded PDF)
# =============================================================================


def build_csv_export(headers: list[str], rows: list[list]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([safe_cell(v) for v in row])
    return buf.getvalue().encode('utf-8-sig')


def build_xlsx_export(sheet_name: str, headers: list[str], rows: list[list]) -> bytes:
    """Generate a valid minimal OOXML .xlsx workbook using Python stdlib zipfile (no extra dependency)."""
    all_rows = [headers] + [[str(v) if v is not None else '' for v in r] for r in rows]

    def _col_letter(idx: int) -> str:
        res = ''
        n = idx + 1
        while n > 0:
            n, rem = divmod(n - 1, 26)
            res = chr(65 + rem) + res
        return res

    sheet_rows_xml = []
    for r_idx, r_vals in enumerate(all_rows, start=1):
        cells = []
        for c_idx, val in enumerate(r_vals):
            ref = f'{_col_letter(c_idx)}{r_idx}'
            escaped = xml_escape(without_control_characters(str(val)))
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escaped}</t></is></c>')
        sheet_rows_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows_xml)}</sheetData>'
        '</worksheet>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{xml_escape(sheet_name[:30])}" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )

    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', content_types)
        zf.writestr('_rels/.rels', root_rels)
        zf.writestr('xl/workbook.xml', workbook_xml)
        zf.writestr('xl/_rels/workbook.xml.rels', wb_rels)
        zf.writestr('xl/worksheets/sheet1.xml', sheet_xml)
    return out.getvalue()


def build_pdf_summary_report(title: str, headers: list[str], rows: list[list]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=1.5 * cm, rightMargin=1.5 * cm, topMargin=1.5 * cm, bottomMargin=1.5 * cm)
    styles = getSampleStyleSheet()
    story = [
        Paragraph(f'<b>Multition Health Tech - {xml_escape(title)}</b>', styles['Heading2']),
        Paragraph(f'Generated: {timezone.now():%Y-%m-%d %H:%M UTC}', styles['Normal']),
        Spacer(1, 0.35 * cm),
    ]
    table_data = [headers] + [[str(v)[:60] if v is not None else '' for v in r] for r in rows[:250]]
    tbl = Table(table_data, repeatRows=1)
    tbl.setStyle(
        TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#102D43')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 8),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')]),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#CBD5E1')),
            ('PADDING', (0, 0), (-1, -1), 4),
        ])
    )
    story.append(tbl)
    doc.build(story)
    return buf.getvalue()
