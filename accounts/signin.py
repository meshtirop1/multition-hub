"""
Rules that every sign-in page shares: attempt limits, the second factor and where the visitor goes next.

The three portals have their own pages and sessions, but one person has one password and one authenticator.
So wrong attempts are counted together, whichever page they were made on.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth import login
from django.core import signing
from django.core.cache import cache
from django.shortcuts import redirect, render
from django.utils.crypto import constant_time_compare, salted_hmac

from accounts.audit import client_network, get_client_ip, log_audit_event
from accounts.models import AuditEvent, User
from accounts.totp import consume_recovery_code, verify_totp_code

SECOND_STEP_SECONDS = 600
USED_CODE_SECONDS = 120  # Longer than an authenticator code can be valid.
DEVICE_COOKIE = 'mlt_device_'
DEVICE_SECONDS = 90 * 24 * 3600
MOST_DEVICE_COOKIES = 5  # On a computer that many people share.
LOCKED_MESSAGE = 'Too many failed sign-in attempts. Please wait 15 minutes and try again.'


def count_attempt(key: str, seconds: int) -> int:
    """How often this key was counted in the window, including now. Holds under simultaneous calls."""
    if cache.add(key, 1, timeout=seconds):
        return 1
    try:
        return cache.incr(key)
    except ValueError:  # It ran out between the two calls.
        cache.set(key, 1, timeout=seconds)
        return 1


def typed_email(request) -> str:
    """The address as typed, cut to what an email column can hold."""
    return (request.POST.get('email') or '').replace('\x00', '').strip().lower()[:254]


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:32]


def _key(kind: str, *parts) -> str:
    return f'signin:{kind}:{hash_text("|".join(str(part) for part in parts))}'


@dataclass(frozen=True)
class Limit:
    name: str
    key: str
    most: int
    clears: bool  # A right password clears it. The others only take back that one attempt.


def _limits(request, email: str) -> list[Limit]:
    """
    What one password attempt counts for.

    Guesses at an account count together from everywhere, so many addresses do not bring more of them. Somebody who
    types wrong passwords on purpose can use that up, but not the attempts of a known device, which has its own.
    """
    if device := known_device(request, email):
        return [Limit('device', _key('device', device), settings.LOGIN_MAX_ATTEMPTS, True)]
    address = client_network(request)
    limits = [Limit('address', _key('address', address), settings.LOGIN_MAX_ATTEMPTS_PER_ADDRESS, False)]
    if email:  # An empty form is not a guess at an account.
        limits += [
            Limit('address_and_account', _key('password', address, email), settings.LOGIN_MAX_ATTEMPTS, True),
            Limit('account', _key('account', email), settings.LOGIN_MAX_ATTEMPTS_PER_ACCOUNT, False),
        ]
    return limits


def may_try_password(request, email: str) -> bool:
    """
    Count one password attempt, before the password is looked at.

    It stops at the first limit that is used up. So one address alone can never use up the limit of an account.
    """
    counted = request.signin_counted = []
    for limit in _limits(request, email):
        count = count_attempt(limit.key, settings.LOGIN_LOCKOUT_SECONDS)
        counted.append((limit, count))
        if count > limit.most:
            log_audit_event(
                action='auth.login.locked_out',
                resource_type='user',
                actor_email=email,
                outcome=AuditEvent.Outcome.DENIED,
                request=request,
                metadata={'limit': limit.name, 'attempts': count},
            )
            return False
    return True


def password_refused(request, email: str) -> None:
    for limit, count in request.signin_counted:
        if count == limit.most:
            _record_lockout(request, email, f'{count} failed sign-in attempts ({limit.name.replace("_", " ")})')
            break
    log_audit_event(
        action='auth.login.failed',
        resource_type='user',
        actor_email=email,
        outcome=AuditEvent.Outcome.FAILURE,
        request=request,
        metadata={'attempts': {limit.name: count for limit, count in request.signin_counted}},
    )


def password_accepted(request) -> None:
    for limit, _ in request.signin_counted:
        if limit.clears:
            cache.delete(limit.key)
            continue
        try:
            cache.decr(limit.key)
        except ValueError:  # It ran out in the meantime.
            pass


# ---------------------------------------------------------------------------
# Known devices
# ---------------------------------------------------------------------------


def _device_cookie(email: str) -> str:
    return DEVICE_COOKIE + salted_hmac('accounts.signin.device-name', email).hexdigest()[:16]


def _device_mark(user, device: str) -> str:
    """It depends on the stored password, so a new password makes every known device unknown."""
    return salted_hmac('accounts.signin.device', f'{user.pk}|{device}|{user.password}', algorithm='sha256').hexdigest()


def known_device(request, email: str) -> str:
    """
    The id of a browser that signed in to this account before, or an empty string.

    It only gives attempts of its own. The password and the second factor are asked as always. Without the cookie
    nothing here depends on whether the account exists.
    """
    cookie = request.COOKIES.get(_device_cookie(email)) if email else None
    if not cookie:
        return ''
    try:
        device, mark = signing.loads(cookie, salt=DEVICE_COOKIE, max_age=DEVICE_SECONDS)
    except (signing.BadSignature, TypeError, ValueError):
        return ''
    user = User.objects.filter(email=email, is_active=True).first()
    return device if user and constant_time_compare(mark, _device_mark(user, device)) else ''


def remember_device(request, response, user):
    """Only after a complete sign-in, with the second factor when the account has one. Returns the response."""
    email = user.email.strip().lower()
    device = known_device(request, email) or secrets.token_hex(16)
    name = _device_cookie(email)
    response.set_cookie(
        name,
        signing.dumps([device, _device_mark(user, device)], salt=DEVICE_COOKIE),
        max_age=DEVICE_SECONDS,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite='Strict',
    )
    others = [other for other in request.COOKIES if other.startswith(DEVICE_COOKIE) and other != name]
    for other in others[:max(0, len(others) + 1 - MOST_DEVICE_COOKIES)]:
        response.delete_cookie(other, samesite='Strict')
    return response


def may_confirm_password(user) -> bool:
    """For a page that asks a signed-in person for the password again. An open session must not guess it."""
    return count_attempt(_key('confirm', user.pk), settings.LOGIN_LOCKOUT_SECONDS) <= settings.LOGIN_MAX_ATTEMPTS


def _record_lockout(request, email: str, what: str) -> None:
    from security_ops.models import SecurityIncident

    client_ip = get_client_ip(request)
    SecurityIncident.objects.create(
        category=SecurityIncident.Category.BRUTE_FORCE,
        severity=SecurityIncident.Severity.HIGH,
        title=f'Authentication brute-force lockout triggered for {email or "unknown"}'[:200],
        description=(
            f'{what} from IP {client_ip or "unknown"}. '
            f'Locked for {settings.LOGIN_LOCKOUT_SECONDS // 60} minutes.'
        ),
        source_ip=client_ip,
        request_path=request.path[:300],
        request_id=getattr(request, 'request_id', ''),
        actor_email=email,
        blocked=True,
    )


# ---------------------------------------------------------------------------
# Second factor
# ---------------------------------------------------------------------------


class TooManyCodes(Exception):
    """This account has used up its guesses for now."""


class UsedCode(Exception):
    """The right code, but it was used before. Somebody may have seen it."""

    message = 'This code was already used. Wait for the next one.'


def check_second_factor(request, user, code: str, *, recovery_codes: bool = False) -> str:
    """
    ``'totp'``, ``'recovery_code'`` or, for a wrong code, an empty string. Raises ``TooManyCodes`` and ``UsedCode``.

    Guesses are counted for the account, so a new browser or address does not bring new ones.
    """
    key = _key('code', user.pk)
    guesses = count_attempt(key, settings.LOGIN_LOCKOUT_SECONDS)
    if guesses > settings.LOGIN_MAX_ATTEMPTS:
        raise TooManyCodes
    method = ''
    if verify_totp_code(user.totp_secret, code):
        if not _first_use(user, code):
            raise UsedCode
        method = 'totp'
    elif recovery_codes and consume_recovery_code(user, code):
        method = 'recovery_code'
    if method:
        cache.delete(key)
    elif guesses == settings.LOGIN_MAX_ATTEMPTS:
        _record_lockout(request, user.email, f'{guesses} wrong second-factor codes')
    return method


def _first_use(user, code: str) -> bool:
    """An authenticator code works once, even while the app still shows it."""
    digits = ''.join(ch for ch in code if ch.isdigit())
    return cache.add(_key('used-code', user.pk, digits), 1, timeout=USED_CODE_SECONDS)


def start_second_step(request, user, next_url: str, page: str):
    """The password was right. Remember who it was and ask for the code on ``page``."""
    request.session['pending_mfa_user_id'] = str(user.pk)
    request.session['pending_mfa_next'] = next_url
    request.session['pending_mfa_at'] = int(time.time())
    log_audit_event(
        action='auth.login.mfa_challenge',
        resource_type='user',
        resource_id=str(user.pk),
        actor=user,
        request=request,
    )
    return redirect(page)


def forget_second_step(request) -> None:
    for name in ('pending_mfa_user_id', 'pending_mfa_next', 'pending_mfa_at'):
        request.session.pop(name, None)


def second_step(request, *, login_page: str, finish):
    """
    The page for the second factor of one portal.

    ``finish(request, user, next_url)`` runs after the session is open and returns the response.
    """
    user = User.objects.filter(pk=request.session.get('pending_mfa_user_id'), is_active=True).first()
    fresh = time.time() - request.session.get('pending_mfa_at', 0) <= SECOND_STEP_SECONDS
    if user is None or not fresh or not user.has_totp_enrolled:
        forget_second_step(request)
        return redirect(login_page)

    error_message, status = '', 200
    if request.method == 'POST':
        code = (request.POST.get('code') or '').strip()[:64]
        try:
            method = check_second_factor(request, user, code, recovery_codes=True)
        except TooManyCodes:
            method, status, error_message = '', 429, 'Too many wrong codes. Please wait 15 minutes and try again.'
        except UsedCode as exc:
            method, error_message = '', exc.message
        if method:
            next_url = request.session.get('pending_mfa_next') or ''
            forget_second_step(request)
            login(request, user, backend='django.contrib.auth.backends.ModelBackend')
            log_audit_event(
                action='auth.login.mfa_verified',
                resource_type='user',
                resource_id=str(user.pk),
                actor=user,
                request=request,
                metadata={'method': method},
            )
            if method == 'recovery_code':
                from django.contrib import messages

                messages.warning(
                    request,
                    f'Signed in with a one-time recovery code ({len(user.mfa_recovery_hashes)} remaining).',
                )
            return remember_device(request, finish(request, user, next_url), user)
        log_audit_event(
            action='auth.login.mfa_failed',
            resource_type='user',
            resource_id=str(user.pk),
            actor=user,
            outcome=AuditEvent.Outcome.FAILURE,
            request=request,
        )
        error_message = error_message or 'Invalid authenticator code or recovery code. Please try again.'

    return render(
        request,
        'accounts/mfa_verify.html',
        {'pending_email': user.email, 'error_message': error_message, 'login_page': login_page},
        status=status,
    )
