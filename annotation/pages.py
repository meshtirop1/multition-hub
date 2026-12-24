"""What the pages for labelling and for checking have in common: who gets in, the headers and the answers in JSON."""

from __future__ import annotations

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponse, JsonResponse
from django.views.decorators.cache import cache_control

from accounts.portals import PORTAL_LOGIN_URLS

# Stricter than the rest of the site: scripts and pictures come from this site only, so nothing on the page can
# send a picture of a client to another address. The colour of the division is a small style block in the page.
PAGE_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; font-src 'self'; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)
CONTENT_POLICY = "default-src 'none'; sandbox; frame-ancestors 'none'"


def private_page(view):
    """Signed-in people of this portal. No cache keeps the answer."""

    @cache_control(private=True, no_store=True)
    @wraps(view)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path(), PORTAL_LOGIN_URLS[request.portal])
        response = view(request, *args, **kwargs)
        response.setdefault('Content-Security-Policy', PAGE_POLICY)
        return response

    return _wrapped


def content_response(content: bytes, content_type: str) -> HttpResponse:
    """A picture or a text to label. No name, no date and nothing else that says where it comes from."""
    if content_type.startswith('text/'):
        content_type = 'text/plain; charset=utf-8'
    return HttpResponse(content, content_type=content_type, headers={
        'Content-Security-Policy': CONTENT_POLICY, 'X-Content-Type-Options': 'nosniff',
    })


def refused(message, *, over: bool = False) -> JsonResponse:
    """A step that was not possible. ``over`` says that the page has to go on to the next one."""
    return JsonResponse({'message': str(message), 'over': over}, status=409)
