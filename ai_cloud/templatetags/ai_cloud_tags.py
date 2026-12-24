from django import template
from django.utils.html import format_html

from accounts.role_registry import roles, roles_with

register = template.Library()

LOOKS = {'approved': 'success', 'stopped': 'danger', 'received': 'muted'}
CONTRACT_LOOKS = {'approved': 'success', 'proposed': 'warning', 'refused': 'danger'}
CALL_LOOKS = {'succeeded': 'success', 'running': 'warning', 'failed': 'danger'}


@register.simple_tag
def stage_badge(release):
    """The stage in words, with a colour that only repeats what the words say."""
    return format_html(
        '<span class="badge badge-{}">{}</span>', LOOKS.get(release.stage, 'warning'), release.get_stage_display()
    )


@register.simple_tag
def contract_badge(contract):
    return format_html(
        '<span class="badge badge-{}">{}</span>', CONTRACT_LOOKS.get(contract.status, 'muted'), contract.get_status_display()
    )


@register.simple_tag
def call_badge(call):
    return format_html('<span class="badge badge-{}">{}</span>', CALL_LOOKS[call.state], call.get_state_display())


@register.filter
def role_for(action: str) -> str:
    return ' or '.join(sorted(roles[slug].name for slug in roles_with(action)))
