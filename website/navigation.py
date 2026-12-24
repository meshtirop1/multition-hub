"""
Menus of the public page frame. This file is the one place that decides which links are shown.

A link to a page that does not exist yet stays out of the menus and appears by itself once some app
answers at its address. Templates read all of this from ``SITE_FRAME``.
"""

from __future__ import annotations

from functools import cached_property, lru_cache

from django.conf import settings
from django.urls import Resolver404, resolve, reverse

from accounts.portals import INTERNSHIPS, PORTAL_LOGIN_URLS, PUBLISHING, WORKSPACE, portal_for_path
from divisions.registry import Module
from divisions.services import first_module_url, live_divisions
from publishing.journal_sites import main_site

AI_CLOUD_ADDRESS = '/ai/'

SIGN_IN_CHOICES = [
    (PUBLISHING, 'Publishing', 'Authors, reviewers and editors'),
    (INTERNSHIPS, 'Internships', 'Applicants, interns and supervisors'),
    (WORKSPACE, 'Staff', 'Multition workspace'),
]
# Where someone who is already signed in goes. Each portal has its own session (see accounts.portals).
PORTAL_HOMES = {
    PUBLISHING: 'publishing:author_dashboard',
    INTERNSHIPS: 'internships:applicant_dashboard',
    WORKSPACE: 'workspace:dashboard',
}


@lru_cache(maxsize=32)
def _answers(address: str, _urlconf: str) -> bool:
    try:
        resolve(address)
    except Resolver404:
        return False
    return True


def page_exists(address: str) -> bool:
    """Whether some app answers at this fixed address. Do not ask about divisions: they come and go."""
    return _answers(address, settings.ROOT_URLCONF)


def products_url() -> str:
    """The products page of the first division that has products, or an empty string."""
    return first_module_url(Module.PRODUCTS)


def group_menu(request) -> list[dict]:
    """The main menu: live divisions, then the shared parts of the group."""
    entries = [(division.nav_label, division.get_absolute_url()) for division in live_divisions()]
    if page_exists(AI_CLOUD_ADDRESS):
        entries.append(('AI cloud', AI_CLOUD_ADDRESS))
    entries += [('Journals', reverse('publishing:home')), ('Internships', reverse('internships:home'))]
    return [_entry(request, label, url) for label, url in entries]


def _entry(request, label: str, url: str) -> dict:
    """``current`` is the value for aria-current: this page, or a page somewhere below it."""
    if request.path == url:
        current = 'page'
    else:
        current = 'true' if request.path.startswith(url) else ''
    return {'label': label, 'url': url, 'current': current}


def sign_in(request) -> dict:
    """One choice per portal, because the portals keep separate accounts and sessions."""
    user = getattr(request, 'user', None)
    signed_in = bool(user is not None and user.is_authenticated)
    here = getattr(request, 'portal', None) or portal_for_path(request.path)
    choices = []
    for portal, label, note in SIGN_IN_CHOICES:
        if signed_in and portal == here:
            choices.append({'label': label, 'note': 'You are signed in', 'url': reverse(PORTAL_HOMES[portal])})
        else:
            choices.append({'label': label, 'note': note, 'url': PORTAL_LOGIN_URLS[portal]})
    return {'label': 'Account' if signed_in else 'Sign in', 'choices': choices}


def group_footer_links() -> list[dict]:
    # The first six are the design's footer. The rest were in the old header and footer and have no
    # other link from the new pages.
    links = [
        (label, reverse(name))
        for label, name in [
            ('Verify a certificate', 'internships:verify_certificate'),
            ('For authors', 'publishing:author_guidelines'),
            ('Careers', 'website:careers'),
            ('News', 'website:insights'),
            ('Privacy', 'website:legal_privacy'),
            ('Terms', 'website:legal_terms'),
            ('About', 'website:about'),
            ('Research', 'website:research'),
            ('Papers', 'research_public:papers_list'),
            ('Partnerships', 'website:partnerships'),
            ('Contact', 'website:contact'),
            ('Accessibility', 'website:legal_accessibility'),
        ]
    ]
    products = products_url()
    if products:
        links.append(('Products', products))
    return [{'label': label, 'url': url} for label, url in links]


class SiteFrame:
    """``SITE_FRAME`` in templates. Each part is worked out when a template first uses it."""

    def __init__(self, request):
        self._request = request

    @cached_property
    def home(self) -> str:
        """The first page of Multition, also from the address of a journal, where "/" is the journal."""
        return main_site(self._request) + reverse('website:home')

    @cached_property
    def menu(self) -> list[dict]:
        return group_menu(self._request)

    @cached_property
    def sign_in(self) -> dict:
        return sign_in(self._request)

    @cached_property
    def footer_links(self) -> list[dict]:
        return group_footer_links()
