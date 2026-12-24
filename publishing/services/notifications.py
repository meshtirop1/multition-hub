import logging

from django.conf import settings
from django.core.mail import send_mail

from publishing.models import PublishingNotification

logger = logging.getLogger(__name__)


def notify_user(recipient, subject: str, body: str, event_type: str, manuscript=None) -> PublishingNotification | None:
    """
    Record an in-app notification and dispatch email via the configured Django EMAIL_BACKEND.

    The author of a paper moved from the research desk may have no account. Then nobody is written to.
    """
    if recipient is None:
        return None
    email_sent = False
    if recipient and getattr(recipient, 'email', ''):
        try:
            send_mail(
                subject=f'[Multition Academic Publishing] {subject}',
                message=body,
                from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', 'no-reply@multition.com'),
                recipient_list=[recipient.email],
                fail_silently=False,
            )
            email_sent = True
        except Exception as exc:
            logger.warning('Publishing notification email failed for %s: %s', recipient.email, exc)

    return PublishingNotification.objects.create(
        recipient=recipient,
        manuscript=manuscript,
        event_type=event_type,
        subject=subject[:220],
        body=body,
        email_sent=email_sent,
    )
