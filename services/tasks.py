import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

logger = logging.getLogger(__name__)

# A file still waiting after this time lost its task, for example because the worker was restarted.
RECHECK_AFTER = timedelta(minutes=10)


@shared_task(
    name='services.tasks.send_email', queue='default', autoretry_for=(OSError,), retry_backoff=60, max_retries=5
)
def send_email(to: str, subject: str, text: str, link: str = '') -> None:
    company = settings.MULTITION_SITE.get('COMPANY_NAME', 'Multition')
    body = f'Hello,\n\n{text}\n'
    if link:
        body += f'\nSign in to see it:\n{link}\n'
    send_mail(
        subject=f'{settings.EMAIL_SUBJECT_PREFIX}{subject}'.strip(),
        message=f'{body}\n{company}',
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[to],
        fail_silently=False,
    )


@shared_task(
    name='services.tasks.send_invitation', queue='default', autoretry_for=(OSError,), retry_backoff=60, max_retries=5
)
def send_invitation(user_id: str, role_name: str) -> None:
    """The link is read here and never travels through the queue. The mail does not repeat the typed name."""
    from django.urls import reverse

    from accounts.email import send_invitation_email
    from accounts.models import User
    from reminders.engine import absolute_url

    user = User.objects.filter(pk=user_id, is_active=True, invitation_accepted_at=None).first()
    if user is None or not user.invitation_token:
        return
    link = absolute_url(reverse('accounts:accept_invitation', kwargs={'token': user.invitation_token}))
    if not send_invitation_email(recipient_email=user.email, full_name='', role_name=role_name, invitation_link=link):
        raise ConnectionError('The invitation could not be sent.')


@shared_task(name='services.tasks.check_file', queue='default')
def check_file(file_id: str) -> str:
    from services.files import check_file as check

    return check(file_id)


@shared_task(name='services.tasks.check_waiting_files', queue='default')
def check_waiting_files() -> int:
    """Every ten minutes: files whose check never finished are checked again."""
    from services.models import ProjectFile

    waiting = ProjectFile.objects.filter(
        check_status=ProjectFile.Check.WAITING,
        removed_at__isnull=True,
        uploaded_at__lt=timezone.now() - RECHECK_AFTER,
    ).order_by('uploaded_at').values_list('pk', flat=True)[:50]
    for file_id in waiting:
        check_file.delay(str(file_id))
    return len(waiting)


@shared_task(name='services.tasks.expire_quotes', queue='default')
def expire_quotes() -> int:
    """Every night: close the quotes whose last day has passed."""
    from services.quotes import expire_old_quotes

    return expire_old_quotes()
