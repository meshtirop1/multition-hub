"""The full address of a page of the main site, for emails, payments, sign-in services and search engines."""

from __future__ import annotations

from django.conf import settings


def main_url(request, path: str) -> str:
    """
    ``path`` on the configured main address. Use it for every link that leaves the page: the browser chooses the host
    of a request, so that host only counts while no address is configured, as on the computer of a developer.
    """
    base = settings.SITE_BASE_URL.rstrip('/')
    if not base:
        base = f'{request.scheme}://{settings.JOURNAL_SITES_DOMAIN or request.get_host()}'
    return f'{base}{path}'
