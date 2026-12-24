from django import template

from accounts.profile_media import initials as _initials

register = template.Library()


@register.filter
def initials(name):
    """Two-letter initials for an avatar placeholder."""
    return _initials(str(name or ''))
