"""
Sign in with ORCID, and link a verified ORCID iD to an author account.

- Signed-in author, "Connect ORCID": proves ownership and stores the iD as verified.
- Signed-out visitor, "Sign in with ORCID": logs in the author whose VERIFIED iD matches. If no account is
  linked yet, the iD is held in the session and linked automatically after they sign in or register.
- Staff and other privileged accounts cannot use ORCID sign-in: they must use password + MFA.
- An account with an authenticator app is asked for its code here too.
"""

from __future__ import annotations

import hmac
import secrets

from django.contrib import messages
from django.contrib.auth import login
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.audit import log_audit_event
from accounts.email_verification import safe_next
from accounts.signin import start_second_step
from multition.addresses import main_url
from publishing.models import AuthorProfile
from publishing.services import orcid as orcid_client

SESSION_STATE = 'orcid_oauth_state'
SESSION_PENDING = 'orcid_pending_link'


def _redirect_uri(request) -> str:
    return main_url(request, reverse('publishing:orcid_callback'))


def orcid_start_view(request):
    if not orcid_client.is_configured():
        raise Http404('ORCID sign-in is not configured.')
    intent = 'link' if request.user.is_authenticated else 'login'
    state = secrets.token_urlsafe(24)
    request.session[SESSION_STATE] = {
        'state': state,
        'intent': intent,
        'next': safe_next(request, request.GET.get('next', '')),
    }
    return redirect(orcid_client.authorize_url(redirect_uri=_redirect_uri(request), state=state))


def link_verified_orcid(user, orcid_id: str, request=None) -> tuple[bool, str]:
    """Attach a verified iD to ``user``'s author profile unless another account already owns it."""
    owner = AuthorProfile.objects.filter(orcid=orcid_id, orcid_verified_at__isnull=False).exclude(user=user).first()
    if owner:
        return False, f'ORCID iD {orcid_id} is already linked to another account.'
    profile, _ = AuthorProfile.objects.get_or_create(user=user)
    profile.orcid = orcid_id
    profile.orcid_verified_at = timezone.now()
    profile.save(update_fields=['orcid', 'orcid_verified_at', 'updated_at'])
    log_audit_event(
        action='publishing.author.orcid_verified',
        resource_type='author_profile',
        resource_id=str(profile.pk),
        actor=user,
        request=request,
        metadata={'orcid': orcid_id},
    )
    return True, f'ORCID iD {orcid_id} verified and linked to your profile.'


def link_pending_orcid_after_login(request) -> None:
    """Called after password sign-in or registration: finish a 'Sign in with ORCID' that had no account yet."""
    pending = request.session.pop(SESSION_PENDING, None)
    if pending and request.user.is_authenticated:
        ok, msg = link_verified_orcid(request.user, pending['orcid'], request=request)
        (messages.success if ok else messages.warning)(request, msg)


def orcid_callback_view(request):
    saved = request.session.pop(SESSION_STATE, None)
    state = request.GET.get('state', '')
    if not saved or not state or not hmac.compare_digest(saved['state'], state):
        messages.error(request, 'The ORCID sign-in session expired or was invalid. Please try again.')
        return redirect('publishing:login')
    if request.GET.get('error'):
        messages.info(request, 'ORCID sign-in was cancelled.')
        return redirect('publishing:author_profile' if request.user.is_authenticated else 'publishing:login')

    result = orcid_client.exchange_code(code=request.GET.get('code', ''), redirect_uri=_redirect_uri(request))
    if result.get('error'):
        messages.error(request, result['error'])
        return redirect('publishing:author_profile' if request.user.is_authenticated else 'publishing:login')
    orcid_id = result['orcid']

    if saved['intent'] == 'link' and request.user.is_authenticated:
        ok, msg = link_verified_orcid(request.user, orcid_id, request=request)
        (messages.success if ok else messages.error)(request, msg)
        return redirect(saved.get('next') or 'publishing:author_profile')

    profile = (
        AuthorProfile.objects.select_related('user')
        .filter(orcid=orcid_id, orcid_verified_at__isnull=False, user__is_active=True)
        .first()
    )
    if profile is None:
        request.session[SESSION_PENDING] = {'orcid': orcid_id, 'name': result.get('name', '')}
        messages.info(
            request,
            f'No account is linked to ORCID iD {orcid_id} yet. Sign in or register once and we will link it, '
            'so next time you can sign in with ORCID.',
        )
        return redirect('publishing:login')

    user = profile.user
    from accounts.portals import PUBLISHING, can_sign_in, wrong_portal_message

    if not can_sign_in(user, PUBLISHING):
        messages.error(request, wrong_portal_message(user, PUBLISHING))
        return redirect('publishing:login')
    if user.is_privileged:
        messages.error(request, 'Staff accounts must sign in with their password and two-factor authentication.')
        return redirect('publishing:login')

    if user.has_totp_enrolled:
        return start_second_step(request, user, saved.get('next') or '', 'publishing:login_mfa')

    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    log_audit_event(
        action='publishing.author.login_orcid',
        resource_type='user',
        resource_id=str(user.pk),
        actor=user,
        request=request,
        metadata={'orcid': orcid_id},
    )
    messages.success(request, f'Signed in with ORCID iD {orcid_id}.')
    return redirect(saved.get('next') or 'publishing:author_dashboard')


@require_POST
def orcid_disconnect_view(request):
    if not request.user.is_authenticated:
        return redirect('publishing:login')
    profile = AuthorProfile.objects.filter(user=request.user).first()
    if profile and profile.orcid_verified_at:
        old = profile.orcid
        profile.orcid = ''
        profile.orcid_verified_at = None
        profile.save(update_fields=['orcid', 'orcid_verified_at', 'updated_at'])
        log_audit_event(
            action='publishing.author.orcid_disconnected',
            resource_type='author_profile',
            resource_id=str(profile.pk),
            actor=request.user,
            request=request,
            metadata={'orcid': old},
        )
        messages.success(request, 'ORCID iD disconnected.')
    return redirect('publishing:author_profile')
