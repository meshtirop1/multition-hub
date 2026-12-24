"""
The pages of the chat, served in two portals by the same views.

``request.portal`` comes from the address, and so does the session. It chooses the channel, so the address of one
portal never finds a conversation of the other. Whoever may not open a conversation gets the same "not found" as for
one that does not exist.
"""

from __future__ import annotations

import uuid
from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.paginator import Paginator
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts.portals import PORTAL_LOGIN_URLS
from chat import conversations as chat
from chat.channels import Seat, channels

# Scripts come from this site only and none stand in the page, so a message could not run one even without escaping.
PAGE_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; font-src 'self'; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)
CONVERSATIONS_PER_PAGE = 25


def _wants_json(request) -> bool:
    return request.headers.get('Accept', '').startswith('application/json')


def private_page(view):
    """Signed-in people of this portal. No cache keeps the answer."""

    @cache_control(private=True, no_store=True)
    @wraps(view)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            if _wants_json(request):
                return JsonResponse({'error': 'You are signed out.'}, status=401)
            return redirect_to_login(request.get_full_path(), PORTAL_LOGIN_URLS[request.portal])
        response = view(request, *args, **kwargs)
        response.setdefault('Content-Security-Policy', PAGE_POLICY)
        return response

    return _wrapped


def _seat(request, record_id) -> Seat:
    seat = chat.enter(request.portal, request.user, record_id, request=request)
    if seat is None:
        raise Http404
    return seat


def _address(request, name: str, *args) -> str:
    """An address in the portal of this request."""
    return reverse(f'chat:{name}', args=args, current_app=request.resolver_match.namespace)


def _number(text) -> int:
    """A message number from an address or a form. Anything else counts as 0."""
    text = str(text or '')
    if not (text.isascii() and text.isdigit()) or len(text) > 10:
        return 0
    return min(int(text), chat.LARGEST_NUMBER)


def _page(request, template: str, *, status: int = 200, **context):
    channel = channels[request.portal]
    return render(request, f'chat/{template}.html', {**channel.menu(request.user), 'frame': channel.frame, **context}, status=status)


def _news(request, seat: Seat, after: int) -> JsonResponse:
    """What is new, as the same HTML that the page is made of. Without a request the template needs no query."""
    lines, last, more = chat.news(seat, after)
    if last > after:
        chat.record_visit(seat, request)
    html = render_to_string('chat/_lines.html', {
        'lines': lines, 'record_id': seat.record.pk, 'csrf_token': get_token(request),
        'conversation_url': _address(request, 'conversation', seat.record.pk),
    }) if lines else ''
    return JsonResponse({
        'html': html, 'last': last, 'more': more, 'closed': '' if seat.is_open else seat.channel.closed_text,
    })


@private_page
@require_safe
def conversations_view(request):
    channel = channels[request.portal]
    page = Paginator(chat.conversations_of(request.portal, request.user), CONVERSATIONS_PER_PAGE).get_page(request.GET.get('page'))
    rows = [(record, channel.heading(request.user, record)) for record in page]
    return _page(request, 'conversations', rows=rows, page_obj=page)


@private_page
@require_http_methods(['GET', 'HEAD', 'POST'])
def conversation_view(request, record_id):
    seat = _seat(request, record_id)
    if request.method == 'POST':
        return _send(request, seat)
    return _conversation(request, seat, before=_number(request.GET.get('before')))


def _conversation(request, seat: Seat, *, before: int = 0, text: str = '', error: str = '', status: int = 200):
    lines, older = chat.latest(seat, before=before)
    if lines:
        chat.record_visit(seat, request)
    return _page(
        request, 'conversation', status=status, seat=seat, lines=lines, older=older, before=before, error=error, text=text,
        client_key=uuid.uuid4(), longest=chat.LONGEST, last=lines[-1].number if lines else 0,
        conversation_url=_address(request, 'conversation', seat.record.pk),
    )


def _send(request, seat: Seat):
    text = request.POST.get('body', '')
    try:
        try:
            key = uuid.UUID(request.POST.get('client_key', ''))
        except ValueError:
            raise chat.ChatRefused('The page is out of date. Send the message again.') from None
        chat.send(seat, text, key)
    except chat.ChatRefused as refusal:
        if _wants_json(request):
            return JsonResponse({'error': str(refusal)}, status=refusal.status)
        return _conversation(request, seat, text=text, error=str(refusal), status=refusal.status)
    if _wants_json(request):
        return _news(request, seat, _number(request.POST.get('after')))
    return redirect(_address(request, 'conversation', seat.record.pk) + '#latest')


@private_page
@require_safe
def news_view(request, record_id):
    """The page asks this every few seconds. It says so in a header, so that asking does not keep a session alive."""
    return _news(request, _seat(request, record_id), _number(request.GET.get('after')))


@private_page
@require_POST
def take_back_view(request, record_id, number):
    seat = _seat(request, record_id)
    try:
        chat.take_back(seat, min(number, chat.LARGEST_NUMBER), request=request)
    except chat.ChatRefused as refusal:
        if _wants_json(request):
            return JsonResponse({'error': str(refusal)}, status=refusal.status)
        messages.error(request, str(refusal))
    if _wants_json(request):
        return _news(request, seat, _number(request.POST.get('after')))
    return redirect(_address(request, 'conversation', seat.record.pk) + '#latest')
