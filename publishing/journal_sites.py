"""
A journal can have its own web address, such as health.multition.com.

Only the public pages of that journal are served there. Everything else, above all signing in, sending a
paper and paying, stays on the main address, so the sessions of the portals never reach another address.
Off until ``JOURNAL_SITES_DOMAIN`` is set. See docs/JOURNAL_ADDRESSES.md.
"""

from __future__ import annotations

from functools import lru_cache

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.contrib.sitemaps.views import sitemap
from django.core.checks import Error, Tags, register
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db.models import Max
from django.http import HttpResponse, HttpResponseNotFound, HttpResponsePermanentRedirect, HttpResponseRedirect
from django.http.request import split_domain_port, validate_host
from django.urls import include, path, reverse

from multition.addresses import main_url
from website.middleware import SENSITIVE_PATH_PREFIXES

# Names that mail, technical services and people expect to belong to Multition itself.
RESERVED_NAMES = frozenset({
    'about', 'account', 'accounts', 'admin', 'ai', 'api', 'app', 'apps', 'archive', 'articles', 'auth', 'autoconfig',
    'autodiscover', 'backup', 'billing', 'blog', 'careers', 'cdn', 'certificates', 'chat', 'client', 'clients', 'cloud',
    'contact', 'db', 'demo', 'dev', 'docs', 'doi', 'edge', 'email', 'files', 'forum', 'ftp', 'git', 'group', 'help', 'home',
    'id', 'imap', 'insights', 'internship', 'internships', 'journal', 'journals', 'legal', 'localhost', 'login', 'mail',
    'media', 'multition', 'mx', 'mx1', 'mx2', 'news', 'ns', 'ns1', 'ns2', 'ns3', 'ns4', 'oai', 'oauth', 'orcid', 'papers',
    'partner', 'partner-portal', 'partners', 'partnerships', 'password', 'pay', 'payment', 'payments', 'pop', 'pop3',
    'portal', 'postmaster', 'press', 'preview', 'privacy', 'prod', 'products', 'publications', 'publishing', 'register',
    'research', 'root', 'sandbox', 'secure', 'security', 'server', 'services', 'shop', 'signin', 'signup', 'smtp', 'ssh',
    'sso', 'staff', 'staging', 'static', 'status', 'store', 'support', 'team', 'technologies', 'terms', 'test', 'verify',
    'vpn', 'web', 'webhook', 'webhooks', 'webmail', 'webmaster', 'workspace', 'ws', 'www',
})

validate_name_format = RegexValidator(
    r'^[a-z][a-z0-9]*(-[a-z0-9]+)*\Z',
    'Use lowercase letters, numbers and single hyphens, starting with a letter. For example: health.',
)


def validate_name_not_reserved(value: str) -> None:
    if value in RESERVED_NAMES:
        raise ValidationError('%(name)s is kept for Multition itself. Choose another word.', params={'name': value})


@register(Tags.security, deploy=True)
def every_journal_host_is_allowed(app_configs, **kwargs):
    domain = settings.JOURNAL_SITES_DOMAIN
    if domain and not validate_host(f'any-journal.{domain}'.split(':')[0], settings.ALLOWED_HOSTS):
        return [Error(
            f'Journals may have an address below {domain}, but the site refuses such addresses.',
            hint=f'Add .{domain} (with the dot) to DJANGO_ALLOWED_HOSTS.',
            id='publishing.E001',
        )]
    return []


class _SiteUrls:
    """All addresses of the main site, with the pages of one journal at the top."""

    def __init__(self, slug: str):
        from multition.urls import urlpatterns as main_pages
        from publishing import public_views as views
        from publishing.feeds import JournalFeed
        from publishing.urls import urlpatterns as publishing

        this = {'slug': slug}
        # The last pattern with a name wins when a link is made, so the short addresses come after the long ones.
        pages = [
            path('publishing/', include(publishing)),
            path('', views.journal_detail_view, this, name='journal_detail'),
            path('archive/', views.journal_archive_view, this, name='journal_archive'),
            path('feed.xml', JournalFeed(), this, name='journal_feed'),
            path('volume/<str:volume>/issue/<str:issue>/', views.journal_issue_view, this, name='journal_issue'),
            path('articles/<slug:slug>/', views.article_detail_view, name='article_detail'),
            path('articles/<slug:slug>/official.pdf', views.article_download_pdf_view, name='article_download_pdf'),
            path(
                'articles/<slug:slug>/versions/<uuid:history_id>.pdf',
                views.article_download_version_pdf_view,
                name='article_download_version_pdf',
            ),
            path('articles/<slug:slug>/cite.bib', views.article_cite_bibtex_view, name='article_cite_bibtex'),
            path('articles/<slug:slug>/cite.ris', views.article_cite_ris_view, name='article_cite_ris'),
            path('articles/<slug:slug>/article.xml', views.article_xml_view, name='article_xml'),
            path('articles/<slug:slug>/pictures/<int:number>/', views.article_picture_view, name='article_picture'),
        ]
        self.urlpatterns = [
            path('robots.txt', _robots),
            path('feed.xml', JournalFeed(), this),
            path('sitemap.xml', sitemap, {'sitemaps': {'journal': _JournalSitemap(slug)}}),
            path('', include((pages, 'publishing'))),
            *main_pages,
        ]


site_urls = lru_cache(maxsize=None)(_SiteUrls)

# First words of the addresses above. Everything else belongs to the main site.
OWN_PAGES = frozenset({'', 'feed.xml', 'archive', 'volume', 'articles', 'robots.txt', 'sitemap.xml', 'favicon.ico'})


def _robots(request):
    lines = ['User-agent: *', 'Allow: /', '', f'Sitemap: {page_url(request, "/sitemap.xml")}']
    return HttpResponse('\n'.join(lines) + '\n', content_type='text/plain; charset=utf-8')


class _JournalSitemap(Sitemap):
    """The pages of one journal, at its own address."""

    changefreq = 'weekly'

    def __init__(self, slug: str):
        self.slug = slug

    def get_domain(self, site=None):
        from publishing.models import Journal

        return own_host(Journal.objects.get(slug=self.slug))

    def items(self):
        from publishing.models import Journal, PublicationRecord

        articles = PublicationRecord.objects.public().filter(journal__slug=self.slug)
        issues = articles.order_by('volume', 'issue').values_list('volume', 'issue').annotate(Max('updated_at'))
        changed = max([Journal.objects.get(slug=self.slug).updated_at, *(moment for *_, moment in issues)])
        return [
            ('journal_detail', {'slug': self.slug}, changed),
            *([('journal_archive', {'slug': self.slug}, changed)] if issues else []),
            *(
                ('journal_issue', {'slug': self.slug, 'volume': volume, 'issue': issue}, moment)
                for volume, issue, moment in issues
            ),
            *(
                ('article_detail', {'slug': slug}, moment)
                for slug, moment in articles.values_list('manuscript__slug', 'updated_at')
            ),
        ]

    def location(self, item):
        name, values, _ = item
        return reverse(f'publishing:{name}', kwargs=values)

    def lastmod(self, item):
        return item[2]


def main_site(request) -> str:
    """What to put before a path to leave the address of a journal. Empty on the main address."""
    if getattr(request, 'journal_site', None):
        return f'{request.scheme}://{settings.JOURNAL_SITES_DOMAIN}'
    return ''


def page_url(request, path: str) -> str:
    """The full address where a page lives: at the journal for its own pages, on the main site for all others."""
    if getattr(request, 'journal_site', None) and path.split('/')[1] in OWN_PAGES:
        return f'{request.scheme}://{request.journal_host}{path}'
    return main_url(request, path)


def own_host(journal) -> str:
    """The host of the journal, or nothing while it has no address of its own."""
    domain = settings.JOURNAL_SITES_DOMAIN
    return f'{journal.subdomain}.{domain}' if domain and journal.subdomain else ''


def public_address(journal, page: str, **values) -> str:
    """The full address of a page of this journal, for work that has no request."""
    host = own_host(journal)
    path_ = reverse(f'publishing:{page}', kwargs=values, urlconf=site_urls(journal.slug) if host else settings.ROOT_URLCONF)
    return f'https://{host}{path_}' if host else f'{settings.SITE_BASE_URL.rstrip("/")}{path_}'


def without_own_address(journals, prefix: str = ''):
    """Leave out the journals that list their own pages for search engines."""
    return journals.filter(**{f'{prefix}subdomain__isnull': True}) if settings.JOURNAL_SITES_DOMAIN else journals


def to_its_address(request, journal) -> HttpResponseRedirect | None:
    """Where to send a reader who asked for a page of this journal at another address, or None."""
    here = getattr(request, 'journal_site', None)
    host = own_host(journal)
    if here == journal.slug or not (host or here):
        return None
    match = request.resolver_match
    page = reverse(
        match.view_name, kwargs=match.kwargs, urlconf=site_urls(journal.slug) if host else settings.ROOT_URLCONF
    )
    query = request.META.get('QUERY_STRING', '')
    # Never permanent: browsers keep those, and a journal may change or lose its address.
    site = f'{request.scheme}://{host}' if host else main_site(request)
    return HttpResponseRedirect(f'{site}{page}{query and "?" + query}')


class JournalSiteMiddleware:
    """
    Serve the main site at its own name, a journal at one word before it, and nothing at any other name below it.

    A port, a last dot and capitals say nothing about which site is meant. Names outside our domain, such as the
    127.0.0.1 of a health check, are left to ``ALLOWED_HOSTS``.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        domain = settings.JOURNAL_SITES_DOMAIN
        if domain:
            host, _ = split_domain_port(request.get_host())
            main, _ = split_domain_port(domain)
            if host.endswith(f'.{main}'):
                elsewhere = self._enter(request, host.removesuffix(f'.{main}'), domain)
                if elsewhere:
                    return elsewhere
        return self.get_response(request)

    def _enter(self, request, name: str, domain: str):
        from publishing.models import Journal

        same_page = f'{request.scheme}://{domain}{request.get_full_path()}'
        reads = request.method in ('GET', 'HEAD')
        if name == 'www':
            return HttpResponsePermanentRedirect(same_page, preserve_request=not reads)
        slug = Journal.objects.public().filter(subdomain=name).values_list('slug', flat=True).first()
        first = request.path_info[1:].split('/')[0]
        if slug and (first in OWN_PAGES or first == f'{settings.INDEXNOW_KEY}.txt'):
            request.journal_site, request.journal_host = slug, f'{name}.{domain}'
            request.urlconf = site_urls(slug)
            return None
        if not reads or (not slug and request.path_info.startswith(SENSITIVE_PATH_PREFIXES)):
            return HttpResponseNotFound('This address only has pages to read.')
        return HttpResponseRedirect(same_page)
