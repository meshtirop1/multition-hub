"""
Tell Bing and the other search engines of IndexNow at once when a public page is new or changed.

Google does not take part and reads the sitemap instead. Off until ``INDEXNOW_KEY`` is set, because it sends
addresses to an outside service. Only addresses that anybody can open are sent. See docs/SEARCH_ENGINES.md.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import post_save

logger = logging.getLogger(__name__)

ENDPOINT = 'https://api.indexnow.org/indexnow'
QUIET_SECONDS = 600  # Saving a record several times in a row sends its address once.
KEY_FORMAT = re.compile(r'[A-Za-z0-9-]{8,128}')


def key() -> str:
    """The key, or nothing while IndexNow is off."""
    value = settings.INDEXNOW_KEY
    return value if KEY_FORMAT.fullmatch(value) and settings.SITE_BASE_URL.startswith('https://') else ''


def _pages_of_article(article) -> list[str]:
    from publishing.journal_sites import public_address

    if not type(article).objects.public().filter(pk=article.pk).exists():
        return []
    journal = article.journal
    return [
        public_address(journal, 'article_detail', slug=article.manuscript.slug),
        public_address(journal, 'journal_issue', slug=journal.slug, volume=article.volume, issue=article.issue),
        public_address(journal, 'journal_detail', slug=journal.slug),
    ]


def _own_page(record) -> list[str]:
    if not type(record).objects.public().filter(pk=record.pk).exists():
        return []
    return [f'{settings.SITE_BASE_URL.rstrip("/")}{record.get_absolute_url()}']


PAGES = {
    'publishing.PublicationRecord': _pages_of_article,
    'website.NewsArticle': _own_page,
    'internships.InternshipOpportunity': _own_page,
}


def _saved(sender, instance, raw=False, **kwargs) -> None:
    if raw or not key():
        return
    # Robust: a problem here must never undo or stop the publication of a paper.
    transaction.on_commit(lambda: _announce(instance), robust=True)


def _announce(record) -> None:
    from website.tasks import tell_search_engines

    fresh = [page for page in PAGES[record._meta.label](record) if cache.add(f'indexnow:{page}', 1, QUIET_SECONDS)]
    if fresh:
        tell_search_engines.delay(fresh)


def register() -> None:
    for label in PAGES:
        post_save.connect(_saved, sender=label, dispatch_uid=f'indexnow:{label}')


def send(pages: list[str]) -> None:
    """One message per host, because each host proves by itself that it knows the key."""
    hosts: dict[str, list[str]] = {}
    for page in pages:
        hosts.setdefault(urlsplit(page).netloc, []).append(page)
    for host, addresses in hosts.items():
        request = urllib.request.Request(
            ENDPOINT,
            data=json.dumps({
                'host': host, 'key': key(), 'keyLocation': f'https://{host}/{key()}.txt', 'urlList': addresses,
            }).encode(),
            headers={'Content-Type': 'application/json; charset=utf-8', 'User-Agent': 'Multition/1.0 (IndexNow)'},
            method='POST',
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            logger.info('IndexNow took %s addresses of %s with status %s', len(addresses), host, response.status)
