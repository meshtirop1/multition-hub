from accounts.middleware import get_current_request_id
from accounts.models import AuditEvent


def get_client_ip(request):
    if request is None:
        return None
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def log_audit_event(
    *,
    action: str,
    resource_type: str,
    resource_id: str = '',
    actor=None,
    actor_email: str = '',
    outcome: str = AuditEvent.Outcome.SUCCESS,
    request=None,
    metadata: dict | None = None,
):
    """Record a security or operational audit event without storing sensitive payloads."""
    resolved_actor = actor
    if resolved_actor is None and request is not None:
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            resolved_actor = user

    resolved_email = actor_email or (resolved_actor.email if resolved_actor else '')
    request_id = getattr(request, 'request_id', '') or get_current_request_id()

    from security_ops.dlp import sanitize_metadata

    cleaned_metadata = sanitize_metadata(metadata or {})

    return AuditEvent.objects.create(
        actor=resolved_actor,
        actor_email=resolved_email,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id else '',
        outcome=outcome,
        request_id=request_id,
        ip_address=get_client_ip(request),
        metadata=cleaned_metadata,
    )
