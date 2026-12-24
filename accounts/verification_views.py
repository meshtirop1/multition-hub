"""Public endpoints for confirming an email address and re-sending the confirmation link."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from accounts.email_verification import mark_verified, resolve_token, safe_next, send_verification_email


def _default_destination(user) -> str:
    from accounts.portals import INTERNSHIPS, PUBLISHING

    if user.portal == PUBLISHING:
        return '/publishing/portal/author/'
    if user.portal == INTERNSHIPS:
        return '/internships/portal/applicant/'
    return '/'


def verify_email_view(request, token):
    user, error = resolve_token(token)
    if error:
        return render(
            request,
            'accounts/verify_email_result.html',
            {'error': error, 'can_resend': request.user.is_authenticated and not request.user.is_email_verified},
            status=400,
        )
    mark_verified(user, request=request)
    messages.success(request, f'Thank you. {user.email} is confirmed.')
    return redirect(safe_next(request, request.GET.get('next', '')) or _default_destination(user))


@login_required
@require_POST
def resend_verification_view(request):
    back = safe_next(request, request.POST.get('next', '')) or _default_destination(request.user)
    if request.user.is_email_verified:
        messages.info(request, 'Your email address is already confirmed.')
    elif send_verification_email(request.user, request, next_url=back):
        messages.success(request, f'We sent a new confirmation link to {request.user.email}.')
    else:
        messages.info(request, 'A confirmation link was sent recently. Please check your inbox (and spam folder) or try again in a minute.')
    return redirect(back)
