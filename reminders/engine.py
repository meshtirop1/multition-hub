"""
Daily reminder engine.

Each rule inspects live data and yields Reminder objects. A reminder's ``key`` identifies the object AND
the stage (for example the 1st or 2nd chase), and is recorded in ReminderLog before delivery, so:

- running the job twice in a day never double-sends,
- a reminder whose delivery raises is rolled back and retried on the next run,
- ``dry_run`` shows exactly what would be sent without sending or recording anything.

The job also performs two pieces of housekeeping that reminders depend on: marking unpaid deployment
invoices OVERDUE after their due date, and expiring internship offers whose acceptance deadline passed.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from reminders.models import ReminderLog

logger = logging.getLogger(__name__)


@dataclass
class Reminder:
    key: str
    kind: str
    recipient_email: str
    deliver: Callable[[], None]
    summary: str = ''


@dataclass
class RunReport:
    dry_run: bool = False
    sent: int = 0
    skipped_already_sent: int = 0
    failed: int = 0
    invoices_marked_overdue: int = 0
    offers_expired: int = 0
    by_kind: dict = field(default_factory=dict)
    planned: list = field(default_factory=list)

    def as_dict(self) -> dict:
        data = {k: v for k, v in self.__dict__.items() if k != 'planned'}
        if self.dry_run:
            data['planned'] = self.planned
        return data


def absolute_url(path: str) -> str:
    base = (getattr(settings, 'SITE_BASE_URL', '') or '').rstrip('/')
    if not base:
        domain = getattr(settings, 'MULTITION_SITE', {}).get('DOMAIN', 'localhost:8000')
        scheme = 'http' if settings.DEBUG else 'https'
        base = f'{scheme}://{domain}'
    return f'{base}{path}'


def _email(to: str, subject: str, body: str) -> Callable[[], None]:
    def deliver():
        send_mail(
            subject=f'{getattr(settings, "EMAIL_SUBJECT_PREFIX", "")}{subject}'.strip(),
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[to],
            fail_silently=False,
        )

    return deliver


def _days_since(moment) -> int:
    """Whole local days between an aware datetime and today (-1 when missing)."""
    if moment is None:
        return -1
    return (timezone.localdate() - timezone.localtime(moment).date()).days


# ---------------------------------------------------------------------------
# Academic publishing
# ---------------------------------------------------------------------------


def peer_review_rules(today: date) -> Iterable[Reminder]:
    from publishing.models import PeerReview
    from publishing.permissions import editors_to_tell
    from publishing.services.notifications import notify_user

    # 1. Invitations nobody answered: chase on day 3 and day 7.
    for review in PeerReview.objects.open().filter(status=PeerReview.Status.ASSIGNED).select_related('reviewer', 'manuscript'):
        age = _days_since(review.assigned_at)
        stage = 'd7' if age >= 7 else 'd3' if age >= 3 else ''
        if not stage or not review.reviewer.email:
            continue
        url = absolute_url(reverse('publishing:reviewer_evaluate', kwargs={'review_id': review.pk}))

        def deliver(review=review, url=url):
            notify_user(
                review.reviewer,
                subject=f'Reminder: review invitation for {review.manuscript.manuscript_number}',
                body=(
                    f'You were invited to review "{review.manuscript.title}". Please accept or decline so the '
                    f'editors can plan the review.\n\nRespond here: {url}'
                ),
                event_type='review_invitation_reminder',
                manuscript=review.manuscript,
            )

        yield Reminder(f'review-invite:{review.pk}:{stage}', 'review_invitation', review.reviewer.email, deliver)

    # 2. Accepted reviews: 3 days before the due date, then on days 1, 7 and 14 after it.
    accepted = PeerReview.objects.open().filter(status=PeerReview.Status.ACCEPTED, due_date__isnull=False).select_related(
        'reviewer', 'manuscript__assigned_editor'
    )
    for review in accepted:
        days_left = (review.due_date - today).days
        if days_left == 3:
            stage = 'due-soon'
        elif days_left < 0:
            overdue = -days_left
            stage = 'overdue-14' if overdue >= 14 else 'overdue-7' if overdue >= 7 else 'overdue-1'
        else:
            continue
        url = absolute_url(reverse('publishing:reviewer_evaluate', kwargs={'review_id': review.pk}))
        ms = review.manuscript

        def deliver(review=review, url=url, stage=stage, ms=ms):
            when = 'is due in 3 days' if stage == 'due-soon' else f'was due on {review.due_date:%d %b %Y}'
            notify_user(
                review.reviewer,
                subject=f'Reminder: your review of {ms.manuscript_number} {when}',
                body=f'Your review of "{ms.title}" {when}.\n\nOpen the review form: {url}',
                event_type='review_due_reminder',
                manuscript=ms,
            )
            PeerReview.objects.filter(pk=review.pk).update(reminder_sent_at=timezone.now())
            for editor in editors_to_tell(ms) if stage == 'overdue-7' else []:
                notify_user(
                    editor,
                    subject=f'Overdue review on {ms.manuscript_number}',
                    body=(
                        f'{review.reviewer.full_name or review.reviewer.email} has not submitted their review of '
                        f'"{ms.title}", due {review.due_date:%d %b %Y}. Consider following up or inviting another reviewer.'
                    ),
                    event_type='review_overdue_editor_alert',
                    manuscript=ms,
                )

        yield Reminder(f'review-due:{review.pk}:{review.due_date:%Y%m%d}:{stage}', 'review_due', review.reviewer.email, deliver)


def author_proof_rules(today: date) -> Iterable[Reminder]:
    from publishing.models import PublicationRecord
    from publishing.services.notifications import notify_user

    pending = PublicationRecord.objects.filter(
        author_proof_status=PublicationRecord.AuthorProofStatus.PENDING_AUTHOR
    ).select_related('manuscript__submitting_author')
    for pub in pending:
        author = pub.manuscript.submitting_author
        if not author or not author.email:
            continue
        if pub.author_proof_deadline:
            days_left = (pub.author_proof_deadline - today).days
            stage = 'deadline-2' if days_left == 2 else 'deadline-0' if days_left == 0 else ''
        else:
            age = _days_since(pub.updated_at)
            stage = 'd7' if age >= 7 else 'd3' if age >= 3 else ''
        if not stage:
            continue
        url = absolute_url(reverse('publishing:manuscript_detail', kwargs={'manuscript_number': pub.manuscript.manuscript_number}))

        def deliver(pub=pub, author=author, url=url):
            deadline = f' by {pub.author_proof_deadline:%d %b %Y}' if pub.author_proof_deadline else ''
            notify_user(
                author,
                subject=f'Action needed: approve your proof for {pub.manuscript.manuscript_number}',
                body=f'Your article proof is waiting for your approval{deadline}.\n\nReview it here: {url}',
                event_type='author_proof_reminder',
                manuscript=pub.manuscript,
            )

        yield Reminder(f'author-proof:{pub.pk}:{stage}', 'author_proof', author.email, deliver)


def publishing_invoice_rules(today: date) -> Iterable[Reminder]:
    from publishing.models import PublishingFeeInvoice
    from publishing.services.notifications import notify_user

    unpaid = PublishingFeeInvoice.objects.filter(status=PublishingFeeInvoice.Status.UNPAID, amount__gt=0).select_related(
        'manuscript__submitting_author'
    )
    for inv in unpaid:
        author = inv.manuscript.submitting_author
        age = _days_since(inv.created_at)
        stage = 'd24' if age >= 24 else 'd10' if age >= 10 else 'd3' if age >= 3 else ''
        if not stage or not author or not author.email:
            continue
        url = absolute_url(reverse('publishing:manuscript_detail', kwargs={'manuscript_number': inv.manuscript.manuscript_number}) + '#fees')

        def deliver(inv=inv, author=author, url=url):
            notify_user(
                author,
                subject=f'Payment reminder: invoice {inv.invoice_number}',
                body=(
                    f'Invoice {inv.invoice_number} ({inv.get_fee_type_display()}, {inv.currency} {inv.amount}) for '
                    f'"{inv.manuscript.title}" is still unpaid.\n\nPay securely or contact the editorial office about a '
                    f'waiver: {url}'
                ),
                event_type='fee_invoice_reminder',
                manuscript=inv.manuscript,
            )

        yield Reminder(f'pub-invoice:{inv.pk}:{stage}', 'publishing_invoice', author.email, deliver)


# ---------------------------------------------------------------------------
# Research institute
# ---------------------------------------------------------------------------


def research_fee_rules(today: date) -> Iterable[Reminder]:
    from research.models import FeeRule, ManuscriptSubmission
    from research.paystack import get_required_fee_amount, is_fee_satisfied

    approved = ManuscriptSubmission.objects.filter(status=ManuscriptSubmission.Status.APPROVED).select_related('call')
    for sub in approved:
        amount = get_required_fee_amount(sub, FeeRule.FeeType.PUBLICATION_FEE)
        if amount <= 0 or is_fee_satisfied(sub, FeeRule.FeeType.PUBLICATION_FEE):
            continue
        age = _days_since(sub.updated_at)
        stage = 'd10' if age >= 10 else 'd3' if age >= 3 else ''
        if not stage or not sub.corresponding_email:
            continue
        url = absolute_url(sub.get_checkout_url())
        body = (
            f'Congratulations again on the acceptance of "{sub.title}" ({sub.submission_code}).\n\n'
            f'Publication is waiting on the USD {amount} publication fee. Pay it, or ask about a waiver, from your '
            f'private submission page:\n{url}\n\nKeep this link confidential.'
        )
        yield Reminder(
            f'research-fee:{sub.pk}:{stage}',
            'research_publication_fee',
            sub.corresponding_email,
            _email(sub.corresponding_email, f'Publication fee reminder for {sub.submission_code}', body),
        )


# ---------------------------------------------------------------------------
# Internships
# ---------------------------------------------------------------------------

ACTIVE_TASK_STATUSES = ('assigned', 'accepted', 'in_progress', 'revision_required')
REPORT_PERIOD_DAYS = {'weekly': 7, 'biweekly': 14, 'monthly': 30}


def internship_rules(today: date) -> Iterable[Reminder]:
    from internships.models import (
        InternshipApplication,
        InternshipEnrollment,
        InternshipOffer,
        InternshipOpportunity,
        InternTask,
    )
    from internships.services.workflows import notify_ims_user

    # 1. Applications whose fee is still unpaid: day 2 and day 7.
    unpaid = InternshipApplication.objects.filter(
        fee_status=InternshipApplication.FeeStatus.UNPAID,
        fee_amount__gt=0,
    ).exclude(opportunity__status=InternshipOpportunity.Status.CANCELLED).exclude(
        status__in=[
            InternshipApplication.Status.DRAFT,
            InternshipApplication.Status.WITHDRAWN,
            InternshipApplication.Status.REJECTED,
        ]
    ).select_related('applicant', 'opportunity')
    for app in unpaid:
        # When it was sent. Applications from before fees held them back only know when recruiters got them.
        sent_at = app.fee_charged_at or app.submitted_at
        if sent_at is None:
            continue
        age = _days_since(sent_at)
        stage = 'd7' if age >= 7 else 'd2' if age >= 2 else ''
        if not stage:
            continue
        path = f'/internships/portal/applicant/applications/{app.application_number}/'

        def deliver(app=app, path=path):
            notify_ims_user(
                recipient=app.applicant,
                event_type='application_fee_reminder',
                subject=f'Complete your application fee: {app.application_number}',
                body=(
                    f'Your application for {app.opportunity.title} is waiting on the {app.fee_currency} {app.fee_amount} '
                    f'processing fee. Pay online or record a payment reference here: {absolute_url(path)}'
                ),
                target_url=path,
            )

        yield Reminder(f'ims-fee:{app.pk}:{stage}', 'internship_fee', app.email, deliver)

    # 2. Offers awaiting a response: 2 days before and on the deadline.
    for offer in InternshipOffer.objects.filter(status=InternshipOffer.Status.ISSUED).select_related('application__applicant'):
        days_left = (offer.acceptance_deadline - today).days
        stage = 'deadline-2' if days_left == 2 else 'deadline-0' if days_left == 0 else ''
        if not stage:
            continue
        app = offer.application
        path = f'/internships/portal/applicant/applications/{app.application_number}/'

        def deliver(offer=offer, app=app, path=path):
            notify_ims_user(
                recipient=app.applicant,
                event_type='offer_deadline_reminder',
                subject=f'Your internship offer {offer.offer_number} expires {offer.acceptance_deadline:%d %b %Y}',
                body=f'Please accept or decline your offer before {offer.acceptance_deadline:%d %b %Y}: {absolute_url(path)}',
                target_url=path,
            )

        yield Reminder(f'ims-offer:{offer.pk}:{stage}', 'internship_offer', app.applicant.email, deliver)

    # 3. Progress reports: one reminder per reporting period once a report is overdue.
    active = InternshipEnrollment.objects.filter(status=InternshipEnrollment.Status.ACTIVE).select_related('intern', 'program')
    for enr in active:
        if enr.program and enr.program.required_reports_count == 0:
            continue
        period = REPORT_PERIOD_DAYS.get(getattr(enr.program, 'reporting_frequency', 'weekly'), 7)
        last = enr.weekly_reports.order_by('-period_end').values_list('period_end', flat=True).first()
        anchor = last or enr.start_date
        if (today - anchor).days < period:
            continue
        bucket = (today - enr.start_date).days // period
        path = f'/internships/portal/intern/{enr.reference_number}/reports/'

        def deliver(enr=enr, path=path, last=last):
            since = f'since {last:%d %b %Y}' if last else 'yet'
            notify_ims_user(
                recipient=enr.intern,
                event_type='progress_report_reminder',
                subject='Reminder: submit your progress report',
                body=f'We have not received a progress report from you {since}. Submit it here: {absolute_url(path)}',
                target_url=path,
            )

        yield Reminder(f'ims-report:{enr.pk}:{bucket}', 'internship_report', enr.intern.email, deliver)

    # 4. Tasks: the day before they are due, and once when overdue (intern and supervisor).
    tasks = InternTask.objects.filter(status__in=ACTIVE_TASK_STATUSES, due_date__isnull=False).select_related(
        'assigned_enrollment__intern', 'assigned_enrollment__supervisor'
    )
    for task in tasks:
        enr = task.assigned_enrollment
        if not enr:
            continue
        days_left = (task.due_date - today).days
        path = f'/internships/portal/tasks/{task.task_code}/'
        if days_left == 1:

            def deliver(task=task, enr=enr, path=path):
                notify_ims_user(
                    recipient=enr.intern,
                    event_type='task_due_reminder',
                    subject=f'Task due tomorrow: {task.title}',
                    body=f'"{task.title}" is due {task.due_date:%d %b %Y}. Open it here: {absolute_url(path)}',
                    target_url=path,
                )

            yield Reminder(f'ims-task:{task.pk}:{task.due_date:%Y%m%d}:due-1', 'internship_task', enr.intern.email, deliver)
        elif days_left < 0:

            def deliver(task=task, enr=enr, path=path):
                notify_ims_user(
                    recipient=enr.intern,
                    event_type='task_overdue',
                    subject=f'Task overdue: {task.title}',
                    body=f'"{task.title}" was due {task.due_date:%d %b %Y}. Please submit it or talk to your supervisor: {absolute_url(path)}',
                    target_url=path,
                )
                if enr.supervisor:
                    notify_ims_user(
                        recipient=enr.supervisor,
                        event_type='task_overdue_supervisor',
                        subject=f'Intern task overdue: {task.title}',
                        body=f'{enr.intern.full_name or enr.intern.email} has not completed "{task.title}" (due {task.due_date:%d %b %Y}).',
                        target_url=path,
                    )

            yield Reminder(f'ims-task:{task.pk}:{task.due_date:%Y%m%d}:overdue', 'internship_task', enr.intern.email, deliver)


# ---------------------------------------------------------------------------
# Hospital / partner invoices
# ---------------------------------------------------------------------------


def deployment_invoice_rules(today: date) -> Iterable[Reminder]:
    from deployments.models import DeploymentInvoice

    overdue = DeploymentInvoice.objects.filter(status=DeploymentInvoice.Status.OVERDUE, due_date__isnull=False).select_related('deployment')
    for inv in overdue:
        days = (today - inv.due_date).days
        stage = 'overdue-14' if days >= 14 else 'overdue-7' if days >= 7 else 'overdue-1' if days >= 1 else ''
        to = (inv.payer_email or inv.deployment.contact_email or '').strip()
        if not stage or not to:
            continue
        body = (
            f'Invoice {inv.invoice_number} for {inv.deployment.organization_name} ({inv.currency} '
            f'{inv.total_currency_amount}) was due on {inv.due_date:%d %b %Y} and is still unpaid.\n\n'
            f'Pay online from the Partner Portal billing page: {absolute_url("/partner-portal/billing/")}\n'
            'If you have already paid by bank transfer, please reply with the transfer reference.'
        )
        yield Reminder(
            f'deploy-invoice:{inv.pk}:{stage}',
            'deployment_invoice',
            to,
            _email(to, f'Overdue invoice {inv.invoice_number}', body),
        )


def data_subject_request_rules(today: date) -> Iterable[Reminder]:
    from security_ops.models import DataSubjectRequest

    to = getattr(settings, 'MULTITION_SITE', {}).get('PRIVACY_EMAIL', '')
    if not to:
        return
    open_requests = DataSubjectRequest.objects.filter(
        status__in=[DataSubjectRequest.Status.RECEIVED, DataSubjectRequest.Status.IDENTITY_VERIFIED]
    )
    for dsr in open_requests:
        days_left = (timezone.localtime(dsr.due_at).date() - today).days
        stage = 'due-2' if days_left == 2 else 'due-0' if days_left == 0 else 'overdue' if days_left < 0 else ''
        if not stage:
            continue
        url = absolute_url(reverse('security_ops:dsr_detail', kwargs={'pk': dsr.pk}))
        when = 'is OVERDUE' if stage == 'overdue' else f'is due {dsr.due_at:%d %b %Y}'
        body = (
            f'Data subject request {dsr.reference} ({dsr.get_request_type_display()}) {when}.\n'
            f'Status: {dsr.get_status_display()}\n\nHandle it here: {url}'
        )
        yield Reminder(f'dsr:{dsr.pk}:{stage}', 'data_subject_request', to, _email(to, f'Privacy request {dsr.reference} {when}', body))


RULES = (
    peer_review_rules,
    author_proof_rules,
    publishing_invoice_rules,
    research_fee_rules,
    internship_rules,
    deployment_invoice_rules,
    data_subject_request_rules,
)


# ---------------------------------------------------------------------------
# Housekeeping the reminders rely on
# ---------------------------------------------------------------------------


def mark_overdue_invoices(today: date) -> int:
    from deployments.models import DeploymentInvoice

    return DeploymentInvoice.objects.filter(status=DeploymentInvoice.Status.ISSUED, due_date__lt=today).update(
        status=DeploymentInvoice.Status.OVERDUE
    )


def expire_lapsed_offers(today: date) -> int:
    from internships.models import InternshipOffer
    from internships.services.workflows import notify_ims_user

    lapsed = list(
        InternshipOffer.objects.filter(status=InternshipOffer.Status.ISSUED, acceptance_deadline__lt=today).select_related(
            'application__applicant'
        )
    )
    for offer in lapsed:
        offer.status = InternshipOffer.Status.EXPIRED
        offer.save(update_fields=['status'])
        notify_ims_user(
            recipient=offer.application.applicant,
            event_type='offer_expired',
            subject=f'Internship offer {offer.offer_number} has expired',
            body=(
                f'The acceptance deadline ({offer.acceptance_deadline:%d %b %Y}) for your offer has passed. '
                'If you still wish to join, please contact the recruitment team.'
            ),
            dedup_key=f'offer-expired:{offer.pk}',
        )
    return len(lapsed)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run_reminders(*, dry_run: bool = False, today: date | None = None) -> RunReport:
    today = today or timezone.localdate()
    report = RunReport(dry_run=dry_run)

    if not dry_run:
        report.invoices_marked_overdue = mark_overdue_invoices(today)
        report.offers_expired = expire_lapsed_offers(today)

    for rule in RULES:
        try:
            reminders = list(rule(today))
        except Exception:  # noqa: BLE001 - one broken rule must not stop the others
            logger.exception('Reminder rule %s failed', rule.__name__)
            report.failed += 1
            continue
        for reminder in reminders:
            if ReminderLog.objects.filter(key=reminder.key).exists():
                report.skipped_already_sent += 1
                continue
            if dry_run:
                report.planned.append({'key': reminder.key, 'kind': reminder.kind, 'to': reminder.recipient_email})
                continue
            try:
                with transaction.atomic():
                    ReminderLog.objects.create(key=reminder.key, kind=reminder.kind, recipient_email=reminder.recipient_email[:254])
                    reminder.deliver()
            except IntegrityError:
                report.skipped_already_sent += 1  # another worker sent it concurrently
                continue
            except Exception:  # noqa: BLE001 - delivery failed: log row rolled back, retried next run
                logger.exception('Reminder %s failed to send', reminder.key)
                report.failed += 1
                continue
            report.sent += 1
            report.by_kind[reminder.kind] = report.by_kind.get(reminder.kind, 0) + 1

    logger.info('Reminder run finished: %s', {k: v for k, v in report.as_dict().items() if k != 'planned'})
    return report
