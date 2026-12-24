"""Slow work of the internship portal."""

from celery import shared_task


@shared_task(name='internships.tasks.issue_batch_certificate', queue='default')
def issue_batch_certificate(item_id: str) -> str:
    """The certificate of one intern of a batch. Safe to run twice."""
    from internships.models import CertificateBatchItem
    from internships.services.certificate_batches import issue_line
    from multition.certificates.batches import work_on

    return work_on(CertificateBatchItem, item_id, issue_line)


@shared_task(name='internships.tasks.tell_applicants_position_cancelled', queue='default')
def tell_applicants_position_cancelled(application_numbers: list[str], reason: str) -> int:
    """One message per applicant. Safe to run twice."""
    from internships.models import InternshipApplication
    from internships.services.workflows import notify_ims_user

    applications = InternshipApplication.objects.filter(
        application_number__in=application_numbers
    ).select_related('applicant__internship_profile', 'opportunity')
    for app in applications.iterator():
        paid = app.fee_status == InternshipApplication.FeeStatus.PAID and app.fee_amount > 0
        notify_ims_user(
            recipient=app.applicant,
            event_type='position_cancelled',
            subject=f'Position cancelled: {app.opportunity.title}',
            body=(
                f'We are sorry: Multition cancelled the position {app.opportunity.title}. Reason: {reason}\n'
                + (
                    'We will refund your application fee. You get a message when that is done.'
                    if paid
                    else 'You do not have to pay anything for this application.'
                )
            ),
            target_url=f'/internships/portal/applicant/applications/{app.application_number}/',
            dedup_key=f'position_cancelled:{app.application_number}',
        )
    return len(application_numbers)
