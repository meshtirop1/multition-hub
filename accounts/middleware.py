import contextvars
import uuid

from django.contrib.sessions.middleware import SessionMiddleware as _DjangoSessionMiddleware

_request_id_ctx = contextvars.ContextVar('multition_request_id', default='')


def get_current_request_id() -> str:
    return _request_id_ctx.get()


class RequestIDMiddleware:
    """Attaches a traceable X-Request-ID to every HTTP request and response."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        incoming = request.headers.get('X-Request-ID', '').strip()
        request_id = incoming[:64] if incoming else uuid.uuid4().hex
        request.request_id = request_id
        token = _request_id_ctx.set(request_id)
        try:
            response = self.get_response(request)
        finally:
            _request_id_ctx.reset(token)
        response['X-Request-ID'] = request_id
        return response


class PartnerPortalIsolationMiddleware:
    """
    Enforces strict boundary isolation (Phase 4): external clinical validation partners
    cannot access internal Multition Workspace operations or internal APIs.
    """

    ALLOWED_WORKSPACE_PREFIXES = (
        '/workspace/login/',
        '/workspace/logout/',
        '/workspace/security/',
        '/workspace/invite/',
    )
    BLOCKED_API_PREFIXES = (
        '/api/v1/workspace/',
        '/api/v1/research/',
        '/api/v1/audit/',
        '/api/v1/security/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user and user.is_authenticated and getattr(user, 'is_partner_only', False):
            path = request.path
            if path == '/workspace/' or path == '/workspace':
                from django.shortcuts import redirect

                return redirect('/partner-portal/')
            if path.startswith('/workspace/') and not any(
                path.startswith(prefix) for prefix in self.ALLOWED_WORKSPACE_PREFIXES
            ):
                from django.http import HttpResponseForbidden
                from accounts.audit import log_audit_event
                from accounts.models import AuditEvent

                log_audit_event(
                    action='partner.isolation.blocked',
                    resource_type='workspace',
                    resource_id=path[:100],
                    outcome=AuditEvent.Outcome.DENIED,
                    request=request,
                )
                return HttpResponseForbidden(
                    'External clinical partner accounts are restricted to the Clinical Partner Portal (/partner-portal/).'
                )
            if any(path.startswith(prefix) for prefix in self.BLOCKED_API_PREFIXES):
                from django.http import JsonResponse
                from accounts.audit import log_audit_event
                from accounts.models import AuditEvent

                log_audit_event(
                    action='partner.isolation.api_blocked',
                    resource_type='api',
                    resource_id=path[:100],
                    outcome=AuditEvent.Outcome.DENIED,
                    request=request,
                )
                return JsonResponse(
                    {'detail': 'External partner accounts may only access /api/v1/partner/ and /api/v1/public/ endpoints.'},
                    status=403,
                )
        return self.get_response(request)



class PortalSessionMiddleware(_DjangoSessionMiddleware):
    """
    Session middleware that keeps one session per portal (see ``accounts.portals``).

    Behaves exactly like ``django.contrib.sessions.middleware.SessionMiddleware`` except that the
    cookie name and path depend on which portal the URL belongs to. It subclasses Django's middleware
    only so the admin's system check recognises it; the request handling below replaces it entirely.
    """

    sync_capable = True
    async_capable = False

    def __init__(self, get_response):
        from importlib import import_module

        from django.conf import settings

        self.get_response = get_response
        self.SessionStore = import_module(settings.SESSION_ENGINE).SessionStore

    def __call__(self, request):
        from accounts.portals import portal_for_path, session_cookie_name

        request.portal = portal_for_path(request.path_info)
        request.session_cookie_name = session_cookie_name(request.portal)
        request.session = self.SessionStore(request.COOKIES.get(request.session_cookie_name))
        response = self.get_response(request)
        return self._save(request, response)

    def _save(self, request, response):
        import time

        from django.conf import settings
        from django.contrib.sessions.backends.base import UpdateError
        from django.contrib.sessions.exceptions import SessionInterrupted
        from django.utils.cache import patch_vary_headers
        from django.utils.http import http_date

        from accounts.portals import session_cookie_path

        try:
            accessed = request.session.accessed
            modified = request.session.modified
            empty = request.session.is_empty()
        except AttributeError:
            return response
        name = request.session_cookie_name
        path = session_cookie_path(request.portal)
        if name in request.COOKIES and empty:
            response.delete_cookie(
                name, path=path, domain=settings.SESSION_COOKIE_DOMAIN, samesite=settings.SESSION_COOKIE_SAMESITE
            )
            need_vary_cookie = True
        else:
            need_vary_cookie = accessed
            if (modified or settings.SESSION_SAVE_EVERY_REQUEST) and not empty:
                if request.session.get_expire_at_browser_close():
                    max_age = None
                    expires = None
                else:
                    max_age = request.session.get_expiry_age()
                    expires = http_date(time.time() + max_age)
                if response.status_code < 500:
                    try:
                        request.session.save()
                    except UpdateError as exc:
                        raise SessionInterrupted(
                            "The request's session was deleted before the request completed."
                        ) from exc
                    response.set_cookie(
                        name,
                        request.session.session_key,
                        max_age=max_age,
                        expires=expires,
                        domain=settings.SESSION_COOKIE_DOMAIN,
                        path=path,
                        secure=settings.SESSION_COOKIE_SECURE or None,
                        httponly=settings.SESSION_COOKIE_HTTPONLY or None,
                        samesite=settings.SESSION_COOKIE_SAMESITE,
                    )
                    need_vary_cookie = True
        if need_vary_cookie:
            patch_vary_headers(response, ('Cookie',))
        return response


class PortalAccountGuardMiddleware:
    """
    Signs a session out if its account does not belong to the portal being visited.

    Sign-in forms already refuse the wrong portal; this catches anything that slips past them
    (an old shared session cookie, a change of portal by an administrator).

    A session also stays in the portal where it began. The browser keeps the cookies apart, but somebody who copies
    the value of one cookie into another must not get into the next portal, also with an account that may use both.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.contrib.auth import logout

        from accounts.portals import SESSION_PORTAL, WORKSPACE, can_sign_in

        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            portal = getattr(request, 'portal', WORKSPACE)
            began_in = request.session.get(SESSION_PORTAL, portal)
            if began_in != portal or not (user.is_superuser or can_sign_in(user, portal)):
                logout(request)
        return self.get_response(request)
