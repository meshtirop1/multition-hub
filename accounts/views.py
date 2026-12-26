from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.audit import client_network, log_audit_event
from accounts.email import send_mfa_alert_email
from accounts.email_verification import safe_next
from accounts.forms import AcceptInvitationForm, InviteUserForm, WorkspaceLoginForm
from accounts.invitations import send_invitation
from accounts.models import INVITATION_DAYS, AuditEvent, User, UserRoleAssignment
from accounts.permissions import require_workspace_permission
from accounts.role_registry import roles
from accounts.role_services import end_all_grants
from accounts.signin import (
    LOCKED_MESSAGE,
    TooManyCodes,
    UsedCode,
    check_second_factor,
    count_attempt,
    hash_text,
    may_try_password,
    password_accepted,
    password_refused,
    remember_device,
    second_step,
    start_second_step,
    typed_email,
)
from accounts.totp import (
    build_otpauth_uri,
    generate_base32_secret,
    generate_recovery_codes,
    render_qr_svg_data_uri,
    verify_totp_code,
)

RESETS_PER_PERSON = 5  # in an hour
RESETS_PER_ADDRESS = 20


def _default_post_login_url(request, user, requested_next: str | None) -> str:
    requested_next = safe_next(request, requested_next or '')
    if user.is_partner_only:
        return requested_next if requested_next.startswith('/partner-portal/') else '/partner-portal/'
    return requested_next or reverse('workspace:dashboard')


@require_http_methods(['GET', 'POST'])
def workspace_login_view(request):
    """The sign-in page of the workspace, the partner portal and the admin, which share one session."""
    if request.user.is_authenticated:
        return redirect(_default_post_login_url(request, request.user, None))

    requested_next = request.GET.get('next') or request.POST.get('next') or ''
    form = WorkspaceLoginForm(request=request, data=request.POST or None)

    if request.method == 'POST':
        email = typed_email(request)
        if not may_try_password(request, email):
            form = WorkspaceLoginForm(request=request)
            context = {'form': form, 'next': requested_next, 'locked_message': LOCKED_MESSAGE}
            return render(request, 'accounts/login.html', context, status=429)

        if form.is_valid():
            password_accepted(request)
            user = form.get_user()
            target_next = _default_post_login_url(request, user, requested_next)
            if user.has_totp_enrolled:
                return start_second_step(request, user, target_next, 'accounts:mfa_verify')
            login(request, user)
            log_audit_event(
                action='auth.login',
                resource_type='user',
                resource_id=str(user.id),
                actor=user,
                outcome=AuditEvent.Outcome.SUCCESS,
                request=request,
            )
            return remember_device(request, redirect(target_next), user)
        password_refused(request, email)

    return render(request, 'accounts/login.html', {'form': form, 'next': requested_next})


@require_http_methods(['GET', 'POST'])
def mfa_verify_view(request):
    def finish(request, user, next_url):
        return redirect(_default_post_login_url(request, user, next_url))

    return second_step(request, login_page='accounts:login', finish=finish)


class PasswordResetRequestView(auth_views.PasswordResetView):
    """The answer is the same whether or not an email goes out, so it tells nobody who has an account."""

    def form_valid(self, form):
        email = form.cleaned_data['email'].strip().lower()
        for_person = count_attempt(f'signin:reset:{hash_text(email)}', 3600)
        from_address = count_attempt(f'signin:reset-from:{hash_text(client_network(self.request))}', 3600)
        if for_person > RESETS_PER_PERSON or from_address > RESETS_PER_ADDRESS:
            log_audit_event(
                action='auth.password_reset.limited',
                resource_type='user',
                actor_email=email,
                outcome=AuditEvent.Outcome.DENIED,
                request=self.request,
            )
            return redirect(self.get_success_url())
        return super().form_valid(form)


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

    def code_is_right() -> bool:
        try:
            return bool(check_second_factor(request, user, (request.POST.get('totp_code') or '').strip()))
        except TooManyCodes:
            messages.error(request, 'Too many wrong codes. Please wait 15 minutes and try again.')
        except UsedCode as exc:
            messages.error(request, exc.message)
        return False

    if request.method == 'POST':
        action = request.POST.get('action')

        # A session alone must not swap the authenticator: turning the old one off needs its code.
        if action in ('start_totp', 'confirm_totp') and user.has_totp_enrolled:
            request.session.pop('pending_totp_secret', None)
            messages.error(request, 'An authenticator app is already active. Turn it off with a current code first.')
            return redirect('accounts:security')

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
            if user.has_totp_enrolled and code_is_right():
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
            if not user.totp_secret or code_is_right():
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


def _invite(request, email: str, choice: dict, invited_before=None) -> bool:
    """
    Make the account with its role and mail the invitation. Without a mail nothing is kept.

    For somebody who never came, the new invitation replaces the old one, with its role.
    """
    with transaction.atomic():
        user = invited_before
        if user:
            end_all_grants(user, by=request.user, note='Invited again.', request=request)
        else:
            user = User.objects.create_user(email=email, full_name=choice['full_name'], email_verified=False)
        assignment = UserRoleAssignment.objects.create(
            user=user, role=choice['role'], scope=choice['scope'], assigned_by=request.user
        )
        log_audit_event(
            action='user.invited',
            resource_type='user',
            resource_id=str(user.id),
            request=request,
            metadata={'invited_email': user.email, 'role': assignment.role.slug},
        )
        sent = send_invitation(request, user, assignment.role.name)
        transaction.set_rollback(not sent)
    return sent


@require_workspace_permission('can_manage_users', resource_type='user')
def invite_user_view(request):
    form = InviteUserForm(request.POST or None, by=request.user)

    if request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email']
        if _invite(request, email, form.cleaned_data, form.invited_before):
            messages.success(request, f'Invitation created and emailed to {email}. It works for {INVITATION_DAYS} days.')
            form = InviteUserForm(by=request.user)
        else:
            messages.error(request, f'The mail to {email} could not be sent, so nobody was invited. Try again later.')

    recent_assignments = UserRoleAssignment.objects.exclude(role__slug__in=roles).select_related(
        'user', 'role', 'assigned_by'
    )[:25]
    return render(
        request,
        'accounts/invite.html',
        {
            'form': form,
            'recent_assignments': recent_assignments,
        },
    )


@require_http_methods(['GET', 'POST'])
def accept_invitation_view(request, token):
    user = get_object_or_404(User, invitation_token=token, invitation_accepted_at__isnull=True, is_active=True)
    if not user.invitation_is_open:
        return render(request, 'accounts/invitation_ended.html', {'days': INVITATION_DAYS}, status=410)
    form = AcceptInvitationForm(request.POST or None)

    if request.method == 'POST' and form.is_valid():
        user.set_password(form.cleaned_data['password1'])
        user.invitation_accepted_at = timezone.now()
        user.invitation_token = ''
        # The link was in a mail to this address, so whoever opens it can read that mailbox.
        user.email_verified_at = user.email_verified_at or timezone.now()
        user.save(update_fields=['password', 'invitation_accepted_at', 'invitation_token', 'email_verified_at'])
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

