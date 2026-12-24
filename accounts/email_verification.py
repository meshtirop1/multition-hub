"""
Email address verification for self-service sign-ups (authors, internship applicants).

Tokens are stateless signed values (django.core.signing) bound to the user id AND the current email
address, so changing the address invalidates outstanding links. They expire after
EMAIL_VERIFICATION_MAX_AGE_HOURS. Unverified users can sign in and save drafts, but cannot submit,
apply or pay until they confirm their address.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib import messages
from django.core import signing
from django.core.cache import cache
from django.core.mail import send_mail
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode

from accounts.audit import log_audit_event
from multition.addresses import main_url

logger = logging.getLogger(__name__)

SALT = 'accounts.email-verification.v1'
RESEND_COOLDOWN_SECONDS = 60


def _max_age_seconds() -> int:
    return int(getattr(settings, 'EMAIL_VERIFICATION_MAX_AGE_HOURS', 72)) * 3600


def make_token(user) -> str:
    return signing.dumps({'u': str(user.pk), 'e': user.email.lower()}, salt=SALT, compress=True)


def resolve_token(token: str):
    """Return (user, error). error is '' on success, else 'expired' | 'invalid'."""
    from accounts.models import User

    try:
        data = signing.loads(token, salt=SALT, max_age=_max_age_seconds())
    except signing.SignatureExpired:
        return None, 'expired'
    except signing.BadSignature:
        return None, 'invalid'
    user = User.objects.filter(pk=data.get('u'), is_active=True).first()
    if not user or user.email.lower() != str(data.get('e', '')).lower():
        return None, 'invalid'
    return user, ''


def safe_next(request, next_url: str) -> str:
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return next_url
    return ''


def send_verification_email(user, request, *, next_url: str = '', force: bool = False) -> bool:
    """Email a verification link. Throttled to one email per user per minute unless ``force``."""
    if user.is_email_verified:
        return False
    cooldown_key = f'email-verification-sent:{user.pk}'
    if not force and not cache.add(cooldown_key, 1, timeout=RESEND_COOLDOWN_SECONDS):
        return False
    link = main_url(request, reverse('account:verify_email', kwargs={'token': make_token(user)}))
    next_url = safe_next(request, next_url)
    if next_url:
        link = f'{link}?{urlencode({"next": next_url})}'
    hours = int(getattr(settings, 'EMAIL_VERIFICATION_MAX_AGE_HOURS', 72))
    company = getattr(settings, 'MULTITION_SITE', {}).get('COMPANY_NAME', 'Multition Health Tech')
    try:
        send_mail(
            subject=f'Confirm your email address for {company}',
            message=(
                f'Hello {user.full_name or user.email},\n\n'
                f'Please confirm that {user.email} is your email address by opening this link:\n\n'
                f'{link}\n\n'
                f'The link expires in {hours} hours. Until you confirm, you can sign in and save drafts, '
                'but you cannot submit, apply or pay.\n\n'
                "If you did not create this account, you can ignore this email."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
            fail_silently=False,
        )
    except Exception:  # noqa: BLE001 - never break sign-up because SMTP is down; log for admins
        logger.exception('Could not send verification email to user %s', user.pk)
        cache.delete(cooldown_key)
        return False
    return True


def mark_verified(user, request=None) -> None:
    if user.is_email_verified:
        return
    user.email_verified_at = timezone.now()
    user.save(update_fields=['email_verified_at'])
    log_audit_event(
        action='user.email.verified',
        resource_type='user',
        resource_id=str(user.pk),
        actor=user,
        request=request,
    )


def require_verified_email(request, *, redirect_to: str, action: str = 'continue'):
    """
    Gate for actions that need a confirmed address. Returns a redirect response for unverified users
    (with a clear message), or None when the user may proceed.
    """
    user = request.user
    if not user.is_authenticated or user.is_email_verified:
        return None
    sent = send_verification_email(user, request, next_url=redirect_to)
    messages.warning(
        request,
        f'Please confirm your email address to {action}. '
        + (f'We just sent a new link to {user.email}.' if sent else f'Check {user.email} for the confirmation link.'),
    )
    return redirect(redirect_to)
