"""Transactional security and invitation email helpers for Multition Health Tech."""

import logging

from django.conf import settings
from django.core.mail import send_mail

from accounts.models import INVITATION_DAYS

logger = logging.getLogger(__name__)


def _deliver_email(*, subject: str, body: str, recipient_email: str, context_label: str) -> bool:
    if not recipient_email:
        return False
    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient_email],
            fail_silently=False,
        )
        return True
    except Exception as exc:
        logger.warning('Accounts %s email delivery failed for %s: %s', context_label, recipient_email, exc)
        return False


def send_invitation_email(*, recipient_email: str, full_name: str, role_name: str, invitation_link: str) -> bool:
    subject = 'Invitation to Multition Health Tech Platform'
    body = (
        f'Hello {full_name or recipient_email},\n\n'
        f'You have been invited to join Multition Health Tech with the role: {role_name}.\n\n'
        f'Activate your account and set a strong password using the link below:\n'
        f'{invitation_link}\n\n'
        f'The link works for {INVITATION_DAYS} days. After that, ask for a new one.\n\n'
        'If you did not expect this invitation, please contact security@multition.com.\n\n'
        '- Multition Health Tech Governance & Security'
    )
    return _deliver_email(
        subject=subject,
        body=body,
        recipient_email=recipient_email,
        context_label='invitation',
    )


def send_mfa_alert_email(*, recipient_email: str, full_name: str, event_summary: str) -> bool:
    subject = f'Multition Security Notice: {event_summary}'
    body = (
        f'Hello {full_name or recipient_email},\n\n'
        f'Security event recorded on your Multition Health Tech account: {event_summary}.\n'
        'If you did not authorize this change, contact your administrator immediately.\n\n'
        '- Multition Health Tech Security'
    )
    return _deliver_email(
        subject=subject,
        body=body,
        recipient_email=recipient_email,
        context_label='mfa_alert',
    )
