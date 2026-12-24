"""Certificates for many interns at once: who can get one, who is left out and why, and the work on each person."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef

from accounts.audit import log_audit_event
from internships.models import (
    CertificateBatch,
    CertificateBatchItem,
    CertificateTemplate,
    InternshipEnrollment,
    IssuedCertificate,
)
from internships.permissions import is_ims_coordinator
from internships.services.workflows import issue_official_certificate
from internships.tasks import issue_batch_certificate
from multition.certificates import batches
from multition.certificates.drawing import can_print
from reminders.engine import absolute_url

FINISHED = (InternshipEnrollment.Status.COMPLETED, InternshipEnrollment.Status.ALUMNI)


def _with_facts(enrollments):
    """What ``reason_left_out`` and the lists need, without a query for each person."""
    valid = IssuedCertificate.objects.filter(enrollment=OuterRef('pk'), status=IssuedCertificate.Status.VALID)
    return enrollments.select_related('intern', 'department', 'program').annotate(has_certificate=Exists(valid))


def completed_interns():
    """Interns whose completion was approved, the newest first."""
    return _with_facts(
        InternshipEnrollment.objects.filter(status__in=FINISHED, completion_approved_at__isnull=False)
    ).order_by('-actual_end_date', 'reference_number')


def reason_left_out(enrollment, *, replace_valid: bool) -> str:
    """Why this person gets no certificate, or nothing. For rows of ``chosen_interns`` and ``completed_interns``."""
    if enrollment.status not in FINISHED or not enrollment.completion_approved_at:
        return 'The completion of this internship is not approved.'
    if not enrollment.intern.is_active:
        return 'The account is closed.'
    if not enrollment.intern.full_name.strip():
        return 'There is no name in the account.'
    if not can_print(enrollment.intern.full_name):
        return 'The name has letters that we cannot print.'
    if enrollment.has_certificate and not replace_valid:
        return 'Has a valid certificate already.'
    return ''


def chosen_interns(ids) -> list[InternshipEnrollment]:
    """The people whose ids came with a form."""
    wanted = {InternshipEnrollment._meta.pk.clean(text, None) for text in set(ids)}
    batches.check_size(len(wanted))
    found = list(_with_facts(InternshipEnrollment.objects.filter(pk__in=wanted)).order_by('intern__full_name', 'pk'))
    if len(found) != len(wanted):
        raise ValidationError('Some of these people were not found. Choose again.')
    return found


def split(people, *, replace_valid: bool) -> tuple[list, list]:
    """Who gets a certificate, and who does not, with the reason."""
    ready, left_out = [], []
    for person in people:
        reason = reason_left_out(person, replace_valid=replace_valid)
        if reason:
            left_out.append((person, reason))
        else:
            ready.append(person)
    return ready, left_out


@transaction.atomic
def start_batch(
    batch_id, ids, *, certificate_type: str, template: CertificateTemplate, replace_valid: bool, by, request=None
) -> CertificateBatch:
    """
    Save the list and start the work. ``batch_id`` was made for the preview, so confirming twice starts one batch.
    """
    batch, is_new = CertificateBatch.objects.get_or_create(pk=batch_id, defaults={
        'certificate_type': certificate_type, 'template': template, 'replace_valid': replace_valid, 'created_by': by,
    })
    if not is_new:
        if batch.created_by_id != by.pk:
            raise ValidationError('This list was started already.')
        return batch
    ready, left_out = split(chosen_interns(ids), replace_valid=replace_valid)
    if not ready:
        raise ValidationError('Nobody on this list can get a certificate.')
    CertificateBatchItem.objects.bulk_create([
        *(CertificateBatchItem(batch=batch, enrollment=person) for person in ready),
        *(
            CertificateBatchItem(
                batch=batch, enrollment=person, status=CertificateBatchItem.Status.LEFT_OUT, message=reason,
                finished_at=batch.created_at,
            )
            for person, reason in left_out
        ),
    ])
    log_audit_event(
        action='internships.certificate_batch.started',
        resource_type='certificate_batch',
        resource_id=str(batch.pk),
        actor=by,
        request=request,
        metadata={'type': certificate_type, 'people': len(ready), 'replaces_valid': replace_valid},
    )
    batches.send(batch.items.all(), issue_batch_certificate)
    return batch


def issue_line(item: CertificateBatchItem) -> IssuedCertificate:
    """One person of a batch. Everything is checked again, because time has passed since the preview."""
    batch = item.batch
    if not batch.created_by.is_active or not is_ims_coordinator(batch.created_by):
        raise ValidationError('The person who started this list may no longer issue certificates.')
    person = _with_facts(InternshipEnrollment.objects.filter(pk=item.enrollment_id)).get()
    if reason := reason_left_out(person, replace_valid=batch.replace_valid):
        raise ValidationError(reason)
    return issue_official_certificate(
        enrollment=person,
        issued_by=batch.created_by,
        certificate_type=batch.certificate_type,
        template=batch.template,
        base_url=absolute_url(''),
        replace_valid=batch.replace_valid,
    )


def try_again(batch: CertificateBatch) -> None:
    batches.try_again(batch, issue_batch_certificate)


def valid_certificates(batch: CertificateBatch):
    """The certificates of a batch that still count. Revoked and replaced ones are not handed out again."""
    return IssuedCertificate.objects.filter(
        batch_item__batch=batch, status=IssuedCertificate.Status.VALID
    ).exclude(pdf_file='').order_by('recipient_full_name')
