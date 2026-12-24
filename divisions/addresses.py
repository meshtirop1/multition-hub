"""Which words a division may not use as its address."""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.urls import get_resolver
from django.urls.resolvers import URLResolver

from divisions.registry import Module

# Named in the platform architecture. Most already have a page and are found in the URL patterns too;
# the others (ai, cloud) are promised addresses that have no page yet.
ARCHITECTURE_NAMES = frozenset({
    'account', 'ai', 'api', 'careers', 'cloud', 'internships', 'papers', 'partner-portal', 'publishing',
    'research', 'technologies', 'workspace',
})

validate_slug_format = RegexValidator(
    r'^[a-z][a-z0-9]*(-[a-z0-9]+)*\Z',
    'Use lowercase letters, numbers and single hyphens, starting with a letter. For example: health.',
)


def _first_segments(patterns) -> set[str]:
    """First path segment of every fixed address, looking inside includes that add no segment."""
    found = set()
    for pattern in patterns:
        route = str(pattern.pattern).lstrip('^')
        if not route and isinstance(pattern, URLResolver):
            found |= _first_segments(pattern.url_patterns)
        else:
            found.add(route.split('/')[0])
    # A segment with a converter, such as <division:division>, is not a fixed word.
    return {segment for segment in found if segment and '<' not in segment}


def reserved_slugs() -> set[str]:
    """Read from the live URL patterns each time, so a new page reserves its word by existing."""
    served_files = {url.strip('/').split('/')[0] for url in (settings.STATIC_URL, settings.MEDIA_URL)}
    return (
        _first_segments(get_resolver(settings.ROOT_URLCONF).url_patterns)
        | served_files
        | ARCHITECTURE_NAMES
        | {module.url_segment for module in Module}
    )


def validate_slug_not_reserved(value: str) -> None:
    if value in reserved_slugs():
        raise ValidationError('The site already uses the address /%(slug)s/. Choose another word.', params={'slug': value})
