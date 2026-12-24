from celery import shared_task
from django.conf import settings

from reminders.engine import run_reminders


@shared_task(name='reminders.tasks.send_daily_reminders_task', queue='default')
def send_daily_reminders_task() -> dict:
    """Daily 08:00 (Africa/Nairobi): deadline housekeeping and deduplicated reminder emails."""
    if not getattr(settings, 'REMINDERS_ENABLED', True):
        return {'skipped': 'REMINDERS_ENABLED is false'}
    return run_reminders().as_dict()
