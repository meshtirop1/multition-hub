"""
Multi-layered HTTP defense middleware for hospital-grade security:
  Layer 1: SecurityHeadersAndCSPHeadersMiddleware - CSP, Permissions-Policy, COOP/CORP, strict no-store cache headers
  Layer 2: HospitalWAFAndDLPMiddleware - IP blocklist, SQLi/XSS/Path-Traversal/CMDi blocking, PHI/secret DLP guardrail
  Layer 3: StrictSessionAndMFAEnforcementMiddleware - clinical idle session timeout & privileged MFA enforcement
"""

from __future__ import annotations

import re
import time
from datetime import timedelta
from urllib.parse import unquote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.utils import timezone

from accounts.audit import get_client_ip, log_audit_event
from accounts.models import AuditEvent
from security_ops.dlp import scan_text_for_phi
from security_ops.models import IPBlockRule, SecurityIncident

SENSITIVE_PATH_PREFIXES = (
    '/workspace/',
    '/partner-portal/',
    '/admin/',
    '/account/',
    '/publishing/portal/',
    '/internships/portal/',
    '/api/v1/workspace/',
    '/api/v1/research/',
    '/api/v1/partner/',
    '/api/v1/deployments/',
    '/api/v1/ai/',
    '/api/v1/audit/',
    '/api/v1/security/',
)

# High-confidence WAF signatures to block exploit probes without harming normal clinical/research content
WAF_RULES: tuple[tuple[str, str, re.Pattern], ...] = (
    (
        'WAF-SQLI-UNION',
        'SQL Injection (UNION SELECT / boolean tautology)',
        re.compile(
            r"(?i)(?:\bunion\b\s+(?:all\s+)?\bselect\b|\bfrom\s+information_schema\b|"
            r"'\s*(?:or|and)\s+['\"]?\d+['\"]?\s*=\s*['\"]?\d+|"
            r"\b(?:pg_sleep|benchmark|waitfor\s+delay)\s*\()",
        ),
    ),
    (
        'WAF-XSS-SCRIPT',
        'Cross-Site Scripting (<script> or inline JS event vector)',
        re.compile(r'(?i)(?:<\s*script\b|javascript\s*:\s*\w+|on(?:error|load|click|mouseover)\s*=\s*[\'"]?\w)'),
    ),
    (
        'WAF-PATH-TRAVERSAL',
        'Directory / Path Traversal Attempt',
        re.compile(r'(?i)(?:\.\./\.\./|\.\.\\\.\.\\|/etc/passwd|/etc/shadow|win\.ini)'),
    ),
    (
        'WAF-CMD-INJECTION',
        'OS Command Injection Attempt',
        re.compile(r'(?:;\s*(?:cat|ls|whoami|id|curl|wget|bash|sh|nc)\s+|\|\s*(?:bash|sh|powershell)\b|`[^`]{2,40}`)'),
    ),
)

# Paths where WAF skips body scanning (e.g., Paystack webhook uses HMAC verification)
WAF_EXEMPT_BODY_PATHS = (
    '/api/v1/research/payments/paystack/webhook/',
    # Checks the key first and refuses everything that is not declared. Numbers of a harmless table could look like
    # an identity number here, and a few of those would lock the client out.
    '/api/v1/ai/run',
)

# Paths where DLP checks are relaxed for authenticated security staff reviewing findings
DLP_EXEMPT_PATHS = (
    '/workspace/security-ops/',
    '/api/v1/security/',
    '/workspace/login/',
    '/admin/',
)


def is_ip_blocked(ip_address: str | None) -> str | None:
    """Return block reason if IP is blocked in Redis/cache or IPBlockRule table."""
    if not ip_address:
        return None
    cache_key = f'secops:ipblock:{ip_address}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached or None

    rule = IPBlockRule.objects.filter(ip_address=ip_address, is_active=True).first()
    if rule and rule.is_currently_enforced:
        cache.set(cache_key, rule.reason, timeout=120)
        return rule.reason
    cache.set(cache_key, '', timeout=60)
    return None


def record_ip_strike(ip_address: str | None, *, reason: str) -> bool:
    """Track malicious strikes in Redis/cache and auto-block repeat offenders."""
    if not ip_address:
        return False
    strike_key = f'secops:strikes:{ip_address}'
    strikes = cache.get(strike_key, 0) + 1
    cache.set(strike_key, strikes, timeout=900)  # 15-minute window
    threshold = getattr(settings, 'WAF_AUTO_BLOCK_STRIKES', 5)
    if strikes >= threshold:
        expires = timezone.now() + timedelta(minutes=getattr(settings, 'WAF_AUTO_BLOCK_MINUTES', 60))
        IPBlockRule.objects.update_or_create(
            ip_address=ip_address,
            defaults={
                'reason': f'Auto-blocked after {strikes} security violations ({reason})',
                'is_active': True,
                'expires_at': expires,
            },
        )
        cache.set(f'secops:ipblock:{ip_address}', f'Auto-blocked ({reason})', timeout=120)
        return True
    return False


def _block_response(request, detail: str, status: int = 403):
    if request.path.startswith('/api/'):
        return JsonResponse({'detail': detail, 'request_id': getattr(request, 'request_id', '')}, status=status)
    return HttpResponse(detail, status=status)


class SecurityHeadersAndCSPHeadersMiddleware:
    """
    Enforces strict browser defense-in-depth headers and prevents caching of
    sensitive clinical, research, and administrative responses.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        # Strict CSP compatible with our self-hosted CSS, JS and fonts, and inline SVG visuals
        if 'Content-Security-Policy' not in response:
            response['Content-Security-Policy'] = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "font-src 'self' data:; "
                "img-src 'self' data: https:; "
                "connect-src 'self'; "
                "frame-ancestors 'none'; "
                "object-src 'none'; "
                "base-uri 'self'; "
                "form-action 'self' https://checkout.paystack.com;"
            )
        response.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=(), payment=(), usb=()')
        response.setdefault('X-Content-Type-Options', 'nosniff')
        response.setdefault('Cross-Origin-Opener-Policy', 'same-origin')
        response.setdefault('Cross-Origin-Resource-Policy', 'same-origin')

        if any(request.path.startswith(prefix) for prefix in SENSITIVE_PATH_PREFIXES):
            response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0, private'
            response['Pragma'] = 'no-cache'
            response['Expires'] = '0'

        return response


class HospitalWAFAndDLPMiddleware:
    """
    Application-layer Web Application Firewall (WAF) and Hospital PHI/Secret DLP Guard.
    Inspects requests for active IP blocks, exploit payloads, and prohibited raw PHI/secret leaks.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not getattr(settings, 'SECURITY_WAF_ENABLED', True):
            return self.get_response(request)

        ip_address = get_client_ip(request)
        block_reason = is_ip_blocked(ip_address)
        if block_reason:
            log_audit_event(
                action='security.waf.ip_blocked',
                resource_type='http_request',
                resource_id=request.path[:100],
                outcome=AuditEvent.Outcome.DENIED,
                request=request,
                metadata={'reason': block_reason},
            )
            return _block_response(request, 'Access denied by Multition Security Policy (IP temporarily blocked).')

        # 1. Inspect URL path and query string for WAF signatures
        decoded_target = unquote(f'{request.path}?{request.META.get("QUERY_STRING", "")}')
        if '\x00' in decoded_target:
            return self._zero_character(request)
        waf_hit = self._match_waf(decoded_target)

        # 2. Inspect POST/PUT/PATCH text payloads (skipping multipart binary uploads & signed webhooks)
        body_text = ''
        if (
            not waf_hit
            and request.method in {'POST', 'PUT', 'PATCH'}
            and not any(request.path.startswith(p) for p in WAF_EXEMPT_BODY_PATHS)
        ):
            content_type = (request.content_type or '').lower()
            if 'multipart/form-data' not in content_type:
                try:
                    body_text = request.body[:65536].decode('utf-8', errors='ignore')
                except Exception:
                    body_text = ''
                if body_text:
                    decoded_body = unquote(body_text)
                    if '\x00' in decoded_body:
                        return self._zero_character(request)
                    waf_hit = self._match_waf(decoded_body)

        if waf_hit:
            rule_id, label = waf_hit
            user = getattr(request, 'user', None)
            actor_email = user.email if (user and user.is_authenticated) else ''
            SecurityIncident.objects.create(
                category=SecurityIncident.Category.WAF_INTRUSION,
                severity=SecurityIncident.Severity.HIGH,
                title=f'{rule_id}: {label} blocked',
                description=f'WAF blocked suspicious {request.method} request targeting {request.path[:200]}.',
                source_ip=ip_address,
                request_path=request.path[:300],
                request_id=getattr(request, 'request_id', ''),
                actor_email=actor_email,
                blocked=True,
                metadata={'rule_id': rule_id, 'method': request.method},
            )
            log_audit_event(
                action='security.waf.blocked',
                resource_type='http_request',
                resource_id=request.path[:100],
                outcome=AuditEvent.Outcome.DENIED,
                request=request,
                metadata={'rule_id': rule_id, 'label': label},
            )
            record_ip_strike(ip_address, reason=rule_id)
            return _block_response(
                request,
                f'Request blocked by Multition Web Application Firewall ({rule_id}).',
            )

        # 3. Hospital PHI / Secret DLP Guard on mutating text requests
        if (
            body_text
            and request.method in {'POST', 'PUT', 'PATCH'}
            and getattr(settings, 'SECURITY_DLP_ENABLED', True)
            and not any(request.path.startswith(p) for p in DLP_EXEMPT_PATHS)
        ):
            dlp_matches = scan_text_for_phi(unquote(body_text))
            if dlp_matches:
                dlp_mode = getattr(settings, 'SECURITY_DLP_MODE', 'block')
                rules = [m.rule_id for m in dlp_matches]
                user = getattr(request, 'user', None)
                actor_email = user.email if (user and user.is_authenticated) else ''
                SecurityIncident.objects.create(
                    category=SecurityIncident.Category.DLP_PHI_LEAK,
                    severity=SecurityIncident.Severity.CRITICAL,
                    title=f'Hospital DLP Violation: {", ".join(rules)}',
                    description=(
                        f'Prohibited raw patient identifier (PHI) or secret pattern detected in '
                        f'{request.method} payload to {request.path[:200]}. Mode={dlp_mode}.'
                    ),
                    source_ip=ip_address,
                    request_path=request.path[:300],
                    request_id=getattr(request, 'request_id', ''),
                    actor_email=actor_email,
                    blocked=(dlp_mode == 'block'),
                    metadata={'rules': rules, 'mode': dlp_mode},
                )
                log_audit_event(
                    action='security.dlp.violation',
                    resource_type='http_request',
                    resource_id=request.path[:100],
                    outcome=AuditEvent.Outcome.DENIED if dlp_mode == 'block' else AuditEvent.Outcome.SUCCESS,
                    request=request,
                    metadata={'rules': rules, 'blocked': dlp_mode == 'block'},
                )
                if dlp_mode == 'block':
                    return _block_response(
                        request,
                        'Blocked by Multition Hospital Data Protection (DLP): raw patient identifiers '
                        '(MRN/SSN/NHIF/Card) or private keys are strictly prohibited in this form/endpoint. '
                        'Use de-identified synthetic codes only.',
                    )

        return self.get_response(request)

    @staticmethod
    def _zero_character(request):
        """No browser sends it, and PostgreSQL answers a query that contains it with an error."""
        return _block_response(request, 'This request contains a character that is not allowed.', status=400)

    @staticmethod
    def _match_waf(text: str) -> tuple[str, str] | None:
        if not text:
            return None
        for rule_id, label, pattern in WAF_RULES:
            if pattern.search(text):
                return rule_id, label
        return None


class StrictSessionAndMFAEnforcementMiddleware:
    """
    Enforces clinical idle session timeouts and mandatory MFA for privileged accounts
    when SECURITY_ENFORCE_PRIVILEGED_MFA is enabled.
    """

    MFA_EXEMPT_PREFIXES = (
        '/workspace/security/',
        '/workspace/logout/',
        '/workspace/login/',
        '/static/',
        '/api/v1/health/',
        '/api/v1/public/',
    )
    # Everything a privileged account can work with. The public sites and the sign-in pages stay open.
    MFA_REQUIRED_PREFIXES = (
        '/workspace/',
        '/admin/',
        '/partner-portal/',
        '/api/',
        '/publishing/portal/',
        '/internships/portal/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user and user.is_authenticated:
            # 1. Clinical idle session timeout
            idle_limit = getattr(settings, 'SESSION_IDLE_TIMEOUT_SECONDS', 1800)
            now_ts = int(time.time())
            last_activity = request.session.get('last_activity_ts')
            if last_activity and (now_ts - int(last_activity)) > idle_limit:
                log_audit_event(
                    action='auth.session.idle_timeout',
                    resource_type='user',
                    resource_id=str(user.id),
                    actor=user,
                    outcome=AuditEvent.Outcome.SUCCESS,
                    request=request,
                    metadata={'idle_seconds': now_ts - int(last_activity)},
                )
                logout(request)
                messages.warning(
                    request,
                    'Your session expired due to inactivity to protect clinical and research data. Please sign in again.',
                )
                from accounts.portals import PORTAL_LOGIN_URLS, WORKSPACE

                return redirect(PORTAL_LOGIN_URLS.get(getattr(request, 'portal', WORKSPACE), '/workspace/login/'))
            # A page that asks for new messages by itself is not a person at work, so it does not keep the session alive.
            if 'X-Background-Request' not in request.headers:
                request.session['last_activity_ts'] = now_ts

            # 2. Mandatory MFA enforcement for privileged roles in production / hardened mode
            if (
                getattr(settings, 'SECURITY_ENFORCE_PRIVILEGED_MFA', False)
                and getattr(user, 'is_privileged', False)
                and not getattr(user, 'has_totp_enrolled', False)
                and request.path.startswith(self.MFA_REQUIRED_PREFIXES)
                and not any(request.path.startswith(p) for p in self.MFA_EXEMPT_PREFIXES)
            ):
                if request.path.startswith('/api/'):
                    return _block_response(request, 'Turn on two-factor sign-in for this account first.')
                messages.warning(
                    request,
                    'Strict Hospital Security Policy requires TOTP Multi-Factor Authentication (MFA) for privileged accounts. Please enroll below.',
                )
                return redirect('accounts:security')

        return self.get_response(request)
