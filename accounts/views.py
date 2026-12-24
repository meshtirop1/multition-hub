from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.audit import log_audit_event
from accounts.email import send_invitation_email, send_mfa_alert_email
from accounts.forms import AcceptInvitationForm, InviteUserForm, WorkspaceLoginForm
from accounts.models import AuditEvent, User, UserRoleAssignment
from accounts.permissions import require_workspace_permission
from accounts.role_registry import roles
from accounts.totp import (
    build_otpauth_uri,
    consume_recovery_code,
    generate_base32_secret,
    generate_recovery_codes,
    render_qr_svg_data_uri,
    verify_totp_code,
)
from multition.addresses import main_url


def _default_post_login_url(user, requested_next: str | None) -> str:
    if user.is_partner_only:
        if requested_next and requested_next.startswith('/partner-portal/'):
            return requested_next
        return '/partner-portal/'
    if requested_next and requested_next.startswith('/'):
        return requested_next
    return reverse('workspace:dashboard')


@require_http_methods(['GET', 'POST'])
def workspace_login_view(request):
    from django.conf import settings
    from django.core.cache import cache

    from accounts.audit import get_client_ip
    from security_ops.models import SecurityIncident

    if request.user.is_authenticated:
        return redirect(_default_post_login_url(request.user, None))

    requested_next = request.GET.get('next') or request.POST.get('next') or ''
    form = WorkspaceLoginForm(request=request, data=request.POST or None)

    if request.method == 'POST':
        attempted_email = (request.POST.get('email') or '').strip().lower()
        client_ip = get_client_ip(request) or 'unknown'
        max_attempts = getattr(settings, 'LOGIN_MAX_ATTEMPTS', 5)
        lockout_seconds = getattr(settings, 'LOGIN_LOCKOUT_SECONDS', 900)
        fail_key = f'secops:loginfail:{client_ip}:{attempted_email}'
        current_fails = cache.get(fail_key, 0)

        if current_fails >= max_attempts:
            log_audit_event(
                action='auth.login.locked_out',
                resource_type='user',
                actor_email=attempted_email,
                outcome=AuditEvent.Outcome.DENIED,
                request=request,
                metadata={'failed_attempts': current_fails},
            )
            form.add_error(
                None,
                'Too many failed sign-in attempts. Access is temporarily locked for 15 minutes to protect clinical data.',
            )
            return render(
                request,
                'accounts/login.html',
                {'form': form, 'next': requested_next},
                status=429,
            )

        if form.is_valid():
            cache.delete(fail_key)
            user = form.get_user()
            target_next = _default_post_login_url(user, requested_next)

            if user.has_totp_enrolled:
                request.session['pending_mfa_user_id'] = str(user.id)
                request.session['pending_mfa_next'] = target_next
                log_audit_event(
                    action='auth.login.mfa_challenge',
                    resource_type='user',
                    resource_id=str(user.id),
                    actor=user,
                    outcome=AuditEvent.Outcome.SUCCESS,
                    request=request,
                )
                return redirect('accounts:mfa_verify')

            login(request, user)
            log_audit_event(
                action='auth.login',
                resource_type='user',
                resource_id=str(user.id),
                actor=user,
                outcome=AuditEvent.Outcome.SUCCESS,
                request=request,
            )
            return redirect(target_next)
        else:
            new_fails = current_fails + 1
            cache.set(fail_key, new_fails, timeout=lockout_seconds)
            if new_fails >= max_attempts:
                SecurityIncident.objects.create(
                    category=SecurityIncident.Category.BRUTE_FORCE,
                    severity=SecurityIncident.Severity.HIGH,
                    title=f'Authentication brute-force lockout triggered for {attempted_email or "unknown"}',
                    description=(
                        f'{new_fails} consecutive failed sign-in attempts from IP {client_ip}. '
                        f'Account/IP pair locked for {lockout_seconds // 60} minutes.'
                    ),
                    source_ip=None if client_ip == 'unknown' else client_ip,
                    request_path=request.path[:300],
                    request_id=getattr(request, 'request_id', ''),
                    actor_email=attempted_email,
                    blocked=True,
                    metadata={'failed_attempts': new_fails},
                )
            log_audit_event(
                action='auth.login.failed',
                resource_type='user',
                actor_email=attempted_email,
                outcome=AuditEvent.Outcome.FAILURE,
                request=request,
                metadata={'attempt_number': new_fails},
            )

    return render(request, 'accounts/login.html', {'form': form, 'next': requested_next})


@require_http_methods(['GET', 'POST'])
def mfa_verify_view(request):
    pending_user_id = request.session.get('pending_mfa_user_id')
    if not pending_user_id:
        return redirect('accounts:login')

    user = User.objects.filter(pk=pending_user_id, is_active=True).first()
    if not user or not user.has_totp_enrolled:
        request.session.pop('pending_mfa_user_id', None)
        request.session.pop('pending_mfa_next', None)
        return redirect('accounts:login')

    error_message = ''
    if request.method == 'POST':
        code = (request.POST.get('code') or '').strip()
        method = ''
        if verify_totp_code(user.totp_secret, code):
            method = 'totp'
        elif consume_recovery_code(user, code):
            method = 'recovery_code'

        if method:
            target_next = request.session.pop('pending_mfa_next', None)
            request.session.pop('pending_mfa_user_id', None)
            login(request, user, backend='django.contrib.auth.backends.ModelBackend')
            log_audit_event(
                action='auth.login.mfa_verified',
                resource_type='user',
                resource_id=str(user.id),
                actor=user,
                outcome=AuditEvent.Outcome.SUCCESS,
                request=request,
                metadata={'method': method},
            )
            if method == 'recovery_code':
                messages.warning(
                    request,
                    f'Signed in with a one-time recovery code ({len(user.mfa_recovery_hashes)} remaining).',
                )
            return redirect(_default_post_login_url(user, target_next))

        log_audit_event(
            action='auth.login.mfa_failed',
            resource_type='user',
            resource_id=str(user.id),
            actor=user,
            outcome=AuditEvent.Outcome.FAILURE,
            request=request,
        )
        error_message = 'Invalid authenticator code or recovery code. Please try again.'

    return render(
        request,
        'accounts/mfa_verify.html',
        {'pending_email': user.email, 'error_message': error_message},
    )


@require_http_methods(['POST'])
@login_required
def workspace_logout_view(request):
    log_audit_event(
        action='auth.logout',
        resource_type='user',
        resource_id=str(request.user.id),
        actor=request.user,
        outcome=AuditEvent.Outcome.SUCCESS,
        request=request,
    )
    logout(request)
    messages.info(request, 'You have been securely signed out of Multition Health Tech.')
    return redirect('website:home')


@login_required
def account_security_view(request):
    user = request.user

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'start_totp':
            secret = generate_base32_secret()
            request.session['pending_totp_secret'] = secret
            messages.info(request, 'Scan the QR code in your authenticator app and enter the 6-digit verification code.')
            return redirect('accounts:security')

        if action == 'cancel_totp':
            request.session.pop('pending_totp_secret', None)
            return redirect('accounts:security')

        if action == 'confirm_totp':
            pending_secret = request.session.get('pending_totp_secret', '')
            code = (request.POST.get('totp_code') or '').strip()
            if pending_secret and verify_totp_code(pending_secret, code):
                plain_codes, hashed_codes = generate_recovery_codes(8)
                user.totp_secret = pending_secret
                user.mfa_enabled = True
                user.mfa_enrolled_at = timezone.now()
                user.mfa_recovery_hashes = hashed_codes
                user.save(update_fields=['totp_secret', 'mfa_enabled', 'mfa_enrolled_at', 'mfa_recovery_hashes'])
                request.session.pop('pending_totp_secret', None)
                request.session['new_recovery_codes'] = plain_codes
                log_audit_event(
                    action='auth.mfa.enrolled',
                    resource_type='user',
                    resource_id=str(user.id),
                    request=request,
                    metadata={'method': 'totp_rfc6238'},
                )
                send_mfa_alert_email(
                    recipient_email=user.email,
                    full_name=user.full_name,
                    event_summary='Authenticator App (TOTP) MFA Enrolled',
                )
                messages.success(request, 'Authenticator App MFA is now active. Save your one-time recovery codes below.')
                return redirect('accounts:security')
            messages.error(request, 'Invalid 6-digit authenticator code. Check device time sync and try again.')
            return redirect('accounts:security')

        if action == 'regenerate_recovery':
            code = (request.POST.get('totp_code') or '').strip()
            if user.has_totp_enrolled and verify_totp_code(user.totp_secret, code):
                plain_codes, hashed_codes = generate_recovery_codes(8)
                user.mfa_recovery_hashes = hashed_codes
                user.save(update_fields=['mfa_recovery_hashes'])
                request.session['new_recovery_codes'] = plain_codes
                log_audit_event(
                    action='auth.mfa.recovery_regenerated',
                    resource_type='user',
                    resource_id=str(user.id),
                    request=request,
                )
                messages.success(request, 'Generated 8 fresh recovery codes. Previous unused codes are invalidated.')
                return redirect('accounts:security')
            messages.error(request, 'Enter a valid current 6-digit authenticator code to regenerate recovery codes.')
            return redirect('accounts:security')

        if action == 'disable_mfa':
            code = (request.POST.get('totp_code') or '').strip()
            verified = (not user.totp_secret) or verify_totp_code(user.totp_secret, code)
            if verified:
                user.mfa_enabled = False
                user.totp_secret = ''
                user.mfa_recovery_hashes = []
                user.mfa_enrolled_at = None
                user.save(update_fields=['mfa_enabled', 'totp_secret', 'mfa_recovery_hashes', 'mfa_enrolled_at'])
                log_audit_event(
                    action='auth.mfa.disabled',
                    resource_type='user',
                    resource_id=str(user.id),
                    request=request,
                )
                send_mfa_alert_email(
                    recipient_email=user.email,
                    full_name=user.full_name,
                    event_summary='Authenticator App (TOTP) MFA Disabled',
                )
                messages.warning(request, 'Authenticator App MFA has been disabled for your account.')
                return redirect('accounts:security')
            messages.error(request, 'Valid 6-digit authenticator code is required to disable MFA.')
            return redirect('accounts:security')

    pending_secret = request.session.get('pending_totp_secret', '')
    otpauth_uri = build_otpauth_uri(user.email, pending_secret) if pending_secret else ''
    qr_svg_uri = render_qr_svg_data_uri(otpauth_uri) if otpauth_uri else ''
    new_recovery_codes = request.session.pop('new_recovery_codes', None)

    recent_events = AuditEvent.objects.filter(actor=user)[:15]
    return render(
        request,
        'accounts/security.html',
        {
            'roles': user.active_roles,
            'recent_events': recent_events,
            'pending_secret': pending_secret,
            'otpauth_uri': otpauth_uri,
            'qr_svg_uri': qr_svg_uri,
            'new_recovery_codes': new_recovery_codes,
            'remaining_recovery_count': len(user.mfa_recovery_hashes or []),
            'base_template': 'base_partner.html' if user.is_partner_only else 'base_workspace.html',
        },
    )


@require_workspace_permission('can_manage_users', resource_type='user')
def invite_user_view(request):
    form = InviteUserForm(request.POST or None)
    invitation_link = None

    if request.method == 'POST' and form.is_valid():
        user = User.objects.create_user(
            email=form.cleaned_data['email'],
            full_name=form.cleaned_data['full_name'],
            is_active=True,
        )
        token = user.generate_invitation()
        assignment = UserRoleAssignment.objects.create(
            user=user,
            role=form.cleaned_data['role'],
            scope=form.cleaned_data['scope'],
            assigned_by=request.user,
        )
        log_audit_event(
            action='user.invited',
            resource_type='user',
            resource_id=str(user.id),
            request=request,
            metadata={'invited_email': user.email, 'role': assignment.role.slug},
        )
        invitation_link = main_url(
            request, reverse('accounts:accept_invitation', kwargs={'token': token})
        )
        send_invitation_email(
            recipient_email=user.email,
            full_name=user.full_name,
            role_name=assignment.role.name,
            invitation_link=invitation_link,
        )
        messages.success(request, f'Invitation created and emailed to {user.email}.')
        form = InviteUserForm()

    recent_assignments = UserRoleAssignment.objects.exclude(role__slug__in=roles).select_related(
        'user', 'role', 'assigned_by'
    )[:25]
    return render(
        request,
        'accounts/invite.html',
        {
            'form': form,
            'invitation_link': invitation_link,
            'recent_assignments': recent_assignments,
        },
    )


@require_http_methods(['GET', 'POST'])
def accept_invitation_view(request, token):
    user = get_object_or_404(User, invitation_token=token, invitation_accepted_at__isnull=True)
    form = AcceptInvitationForm(request.POST or None)

    if request.method == 'POST' and form.is_valid():
        user.set_password(form.cleaned_data['password1'])
        user.invitation_accepted_at = timezone.now()
        user.invitation_token = ''
        user.save(update_fields=['password', 'invitation_accepted_at', 'invitation_token'])
        log_audit_event(
            action='user.invitation.accepted',
            resource_type='user',
            resource_id=str(user.id),
            actor=user,
            request=request,
        )
        messages.success(request, 'Account activated. You can now sign in to Multition Health Tech.')
        return redirect('accounts:login')

    return render(request, 'accounts/accept_invitation.html', {'form': form, 'invited_user': user})

