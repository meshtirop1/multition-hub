"""
Self-service account deletion for the publishing and internship portals.

The person confirms with their password and by typing DELETE. Deletion runs through the same
erasure engine the privacy team uses for data subject requests (``security_ops.privacy``), so the
outcome is identical: personal data is deleted or anonymised, the login is disabled, and only the
records the law or the scholarly record requires are kept (published articles, payments, accepted
internships, security audit events). A completed erasure request is filed for the privacy register.

Records are also found by email address. Somebody who never confirmed the address deletes only the account itself.

Staff accounts cannot delete themselves this way; they are off-boarded by an administrator.
"""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect, render
from django.utils import timezone

CONFIRM_WORD = 'DELETE'


class DeleteAccountForm(forms.Form):
    password = forms.CharField(
        label='Your password',
        widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}),
    )
    confirm = forms.CharField(
        label=f'Type {CONFIRM_WORD} to confirm',
        max_length=20,
        widget=forms.TextInput(attrs={'autocomplete': 'off', 'spellcheck': 'false'}),
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_password(self):
        password = self.cleaned_data['password']
        if not self.user.check_password(password):
            raise forms.ValidationError('That password is not correct.')
        return password

    def clean_confirm(self):
        value = (self.cleaned_data.get('confirm') or '').strip()
        if value != CONFIRM_WORD:
            raise forms.ValidationError(f'Type {CONFIRM_WORD} in capital letters to confirm.')
        return value


def handle_account_deletion(request, *, portal_label: str, base_template: str, cancel_url: str, done_url: str, menu: dict | None = None):
    from accounts.audit import log_audit_event
    from accounts.email import _deliver_email
    from accounts.my_data import PASSWORD_WINDOW, TOO_MANY_PASSWORDS, too_many_passwords
    from publishing.services.rate_limit import rate_limit_exceeded_response
    from security_ops.models import DataSubjectRequest
    from security_ops.privacy import plan_or_execute_erasure

    user = request.user
    if request.method == 'POST' and too_many_passwords(request):
        return rate_limit_exceeded_response(TOO_MANY_PASSWORDS, PASSWORD_WINDOW)
    only_account = not user.is_email_verified
    plan = plan_or_execute_erasure(user.email, only_account=only_account)
    form = DeleteAccountForm(user, request.POST or None)

    if request.method == 'POST' and not plan.blocked_reason and form.is_valid():
        original_email = user.email
        full_name = user.full_name
        user_id = str(user.pk)
        log_audit_event(
            action='account.self_delete',
            resource_type='user',
            resource_id=user_id,
            actor=user,
            request=request,
            metadata={'portal': portal_label},
        )
        executed = plan_or_execute_erasure(original_email, execute=True, only_account=only_account)
        now = timezone.now()
        DataSubjectRequest.objects.create(
            request_type=DataSubjectRequest.RequestType.ERASURE,
            subject_email=original_email,
            status=DataSubjectRequest.Status.COMPLETED,
            identity_check_notes=f'Self-service deletion from the {portal_label}: signed in and re-entered the password.',
            notes='Deleted by the account holder.' + (
                ' The email address was never confirmed, so only the account and its own records were deleted. Records '
                'under this address may belong to another person and were not touched.' if only_account else ''
            ),
            erasure_summary=executed.as_dict(),
            received_at=now,
            completed_at=now,
        )
        logout(request)
        _deliver_email(
            subject=f'Your {portal_label} account has been deleted',
            body=(
                f'Hello {full_name or "there"},\n\n'
                f'Your Multition {portal_label} account was deleted at your request on '
                f'{timezone.localtime(now):%d %B %Y at %H:%M}.\n\n'
                'Your personal details and sign-in have been removed. Records we must keep by law or as part of '
                'the scholarly record (for example published articles, payments, internship work and issued certificates) are kept. A '
                'published article keeps the author details printed on it.\n\n'
                'If you did not do this, reply to this email straight away.\n\n'
                '- Multition Health Tech'
            ),
            recipient_email=original_email,
            context_label='account deletion',
        )
        messages.success(request, 'Your account has been deleted and you have been signed out.')
        return redirect(done_url)

    return render(
        request,
        'accounts/delete_account.html',
        {
            **(menu or {}),
            'base_template': base_template,
            'portal_label': portal_label,
            'plan': plan,
            'only_account': only_account,
            'form': form,
            'cancel_url': cancel_url,
            'confirm_word': CONFIRM_WORD,
        },
    )
