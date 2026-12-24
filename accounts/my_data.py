"""
"Download my data" in the publishing and internship portals.

The same copy the privacy team makes for a request (``security_ops.privacy``), made while the person waits and never
stored. The records are found by email address, so the address must be confirmed first.
"""

from __future__ import annotations

import tempfile

from django import forms
from django.http import FileResponse
from django.shortcuts import render
from django.utils import timezone

from publishing.services.rate_limit import check_rate_limit, rate_limit_exceeded_response

PASSWORD_LIMIT, PASSWORD_WINDOW = 5, 900
COPY_LIMIT, COPY_WINDOW = 3, 86400
TOO_MANY_PASSWORDS = 'Too many tries. Please wait 15 minutes and try again.'


def too_many_passwords(request) -> bool:
    """Pages of an open session that ask for the password again must not be a place to guess it."""
    allowed, _ = check_rate_limit(request, scope='password_again', limit=PASSWORD_LIMIT, window_seconds=PASSWORD_WINDOW)
    return not allowed


class PasswordAgainForm(forms.Form):
    password = forms.CharField(
        label='Your password', widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'})
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_password(self):
        password = self.cleaned_data['password']
        if not self.user.check_password(password):
            raise forms.ValidationError('That password is not correct.')
        return password


def handle_my_data(request, *, portal_label: str, base_template: str, cancel_url: str, menu: dict | None = None):
    from security_ops.privacy import collect_personal_data

    user = request.user
    if request.method == 'POST' and too_many_passwords(request):
        return rate_limit_exceeded_response(TOO_MANY_PASSWORDS, PASSWORD_WINDOW)
    form = PasswordAgainForm(user, request.POST or None)
    if request.method == 'POST' and user.is_email_verified and form.is_valid():
        allowed, retry_after = check_rate_limit(
            request, scope='my_data', limit=COPY_LIMIT, window_seconds=COPY_WINDOW
        )
        if not allowed:
            return rate_limit_exceeded_response(
                f'You can download your data {COPY_LIMIT} times a day. Please try again tomorrow.', retry_after
            )
        return _copy_for(request, portal_label)

    sections = collect_personal_data(user.email)['sections'] if user.is_email_verified else {}
    response = render(
        request,
        'accounts/my_data.html',
        {
            **(menu or {}),
            'base_template': base_template,
            'portal_label': portal_label,
            'inventory': [(part['label'], len(part['records'])) for part in sections.values()],
            'form': form,
            'cancel_url': cancel_url,
            'copy_limit': COPY_LIMIT,
        },
    )
    response['Cache-Control'] = 'private, no-store'
    return response


def _copy_for(request, portal_label: str) -> FileResponse:
    from accounts.audit import log_audit_event
    from accounts.email import _deliver_email
    from security_ops.models import DataSubjectRequest
    from security_ops.privacy import write_export

    user = request.user
    archive = tempfile.TemporaryFile()
    try:
        data = write_export(user.email, archive)
    except BaseException:
        archive.close()
        raise
    archive.seek(0)
    now = timezone.now()
    asked = DataSubjectRequest.objects.create(
        request_type=DataSubjectRequest.RequestType.ACCESS,
        subject_email=user.email,
        status=DataSubjectRequest.Status.COMPLETED,
        identity_check_notes=f'Self-service copy from the {portal_label}: signed in and re-entered the password.',
        notes='Downloaded by the account holder.',
        received_at=now,
        completed_at=now,
    )
    log_audit_event(
        action='privacy.copy.self_service',
        resource_type='data_subject_request',
        resource_id=asked.reference,
        actor=user,
        request=request,
        metadata={'portal': portal_label, 'sections': sorted(data['sections'])},
    )
    _deliver_email(
        subject='A copy of your data was downloaded',
        body=(
            f'Hello {user.full_name or "there"},\n\n'
            f'A copy of your personal data was downloaded from the Multition {portal_label} on '
            f'{timezone.localtime(now):%d %B %Y at %H:%M}.\n\n'
            'If this was not you, change your password and reply to this email straight away.\n\n'
            '- Multition Health Tech'
        ),
        recipient_email=user.email,
        context_label='data copy',
    )
    response = FileResponse(archive, as_attachment=True, filename=f'{asked.reference}-my-data.zip')
    response['Cache-Control'] = 'private, no-store'
    return response
