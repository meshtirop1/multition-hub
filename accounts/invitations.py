"""Invitations to an account. The link goes to the invited address and is shown to nobody else."""

from __future__ import annotations

import logging

from django.conf import settings
from django.urls import reverse

from accounts.email import send_invitation_email
from multition.addresses import main_url

logger = logging.getLogger(__name__)


def send_invitation(request, account, role_name: str) -> bool:
    """Make a new link and mail it. Whether the mail was handed over, or local development goes on without it."""
    link = main_url(request, reverse('accounts:accept_invitation', kwargs={'token': account.generate_invitation()}))
    sent = send_invitation_email(
        recipient_email=account.email, full_name=account.full_name, role_name=role_name, invitation_link=link
    )
    if not sent and settings.DEBUG:
        logger.warning('No mail server, so the invitation for %s is here: %s', account.email, link)
        return True
    return sent
