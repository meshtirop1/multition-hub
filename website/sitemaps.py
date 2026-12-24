"""Dynamic XML Sitemaps for all public indexable pages of Multition Health Tech.

Strictly excludes internal Workspace, Partner Portal, Admin, API, submission checkout,
drafts, and under-review manuscripts.
"""

from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from divisions.registry import providers
from divisions.services import live_divisions, module_url, visible_modules
from publishing.journal_sites import without_own_address
from research.models import ManuscriptSubmission, ResearchCall
from services.models import ServiceOffering
from website.models import CareerRole, NewsArticle, Product, SitePage


class StaticWebsiteSitemap(Sitemap):
    changefreq = 'weekly'

    PAGE_SPECS = [
        ('website:home', 'home', 1.0, 'daily'),
        ('website:research', 'research', 0.9, 'weekly'),
        ('research_public:papers_list', 'papers', 0.9, 'daily'),
        ('research_public:calls_list', 'calls', 0.85, 'weekly'),
        ('website:about', 'about', 0.8, 'monthly'),
        ('website:partnerships', 'partnerships', 0.85, 'monthly'),
        ('website:careers', 'careers', 0.8, 'weekly'),
        ('website:insights', 'insights', 0.85, 'weekly'),
        ('website:contact', 'contact', 0.75, 'monthly'),
        ('website:legal_privacy', 'legal-privacy', 0.5, 'monthly'),
        ('website:legal_terms', 'legal-terms', 0.5, 'monthly'),
        ('website:legal_accessibility', 'legal-accessibility', 0.5, 'yearly'),
    ]

    def items(self):
        return self.PAGE_SPECS

    def location(self, item):
        return reverse(item[0])

    def priority(self, item):
        return item[2]

    def changefreq(self, item):
        return item[3]

    def lastmod(self, item):
        page = SitePage.objects.filter(slug=item[1]).only('updated_at').first()
        return page.updated_at if page else None


class DivisionModuleSitemap(Sitemap):
    """The list pages of live divisions. A module with nothing published has no page, so it is left out."""

    changefreq = 'weekly'
    priority = 0.9

    def items(self):
        return [
            module_url(division, module)
            for division in live_divisions()
            for module in visible_modules(division)
            if providers[module].view
        ]

    def location(self, item):
        return item


class ServiceOfferingSitemap(Sitemap):
    changefreq = 'monthly'
    priority = 0.85

    def items(self):
        return ServiceOffering.objects.public().select_related('division')

    def lastmod(self, obj):
        return obj.updated_at


class PortalLandingSitemap(Sitemap):
    """Public landing and index pages of the Publishing and Internships portals.

    The author and intern directories are left out: person pages are listed only by their own
    sitemaps, once that person has published work or a completed internship.
    """

    PAGE_SPECS = [
        ('publishing:home', 0.9, 'weekly'),
        ('publishing:journals_list', 0.85, 'weekly'),
        ('publishing:publications_repository', 0.85, 'daily'),
        ('publishing:author_guidelines', 0.7, 'monthly'),
        ('publishing:publication_ethics', 0.6, 'monthly'),
        ('publishing:author_templates', 0.6, 'monthly'),
        ('publishing:verify_certificate', 0.4, 'monthly'),
        ('internships:home', 0.9, 'weekly'),
        ('internships:opportunities_list', 0.85, 'daily'),
        ('internships:verify_certificate', 0.5, 'monthly'),
    ]

    def items(self):
        return self.PAGE_SPECS

    def location(self, item):
        return reverse(item[0])

    def priority(self, item):
        return item[1]

    def changefreq(self, item):
        return item[2]


class CustomSitePageSitemap(Sitemap):
    changefreq = 'monthly'
    priority = 0.7

    def items(self):
        return SitePage.objects.filter(is_custom_page=True, is_published=True)

    def lastmod(self, obj):
        return obj.updated_at


class ProductSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.85

    def items(self):
        return Product.objects.public()

    def lastmod(self, obj):
        return obj.updated_at


class NewsArticleSitemap(Sitemap):
    changefreq = 'monthly'
    priority = 0.75

    def items(self):
        return NewsArticle.objects.public()

    def lastmod(self, obj):
        return obj.updated_at


class CareerRoleSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.75

    def items(self):
        return CareerRole.objects.filter(is_open=True)

    def lastmod(self, obj):
        return obj.created_at


class ApprovedPaperSitemap(Sitemap):
    changefreq = 'monthly'
    priority = 0.95

    def items(self):
        return ManuscriptSubmission.objects.filter(
            status__in=[ManuscriptSubmission.Status.PUBLISHED, ManuscriptSubmission.Status.RETRACTED],
            published_at__isnull=False,
            moved_to__isnull=True,  # PublishingArticleSitemap lists the ones a journal has now.
        )

    def lastmod(self, obj):
        return obj.updated_at


class ResearchCallSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.8

    def items(self):
        return ResearchCall.objects.filter(is_open=True)

    def location(self, obj):
        return reverse('research_public:call_apply', kwargs={'slug': obj.slug})

    def lastmod(self, obj):
        return obj.created_at


class PublishingJournalSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.9

    def items(self):
        from publishing.models import Journal

        return without_own_address(Journal.objects.public())

    def lastmod(self, obj):
        return obj.updated_at


class PublishingArticleSitemap(Sitemap):
    changefreq = 'monthly'
    priority = 0.95

    def items(self):
        from publishing.models import PublicationRecord

        return without_own_address(
            PublicationRecord.objects.filter(is_published=True).select_related('manuscript'), 'journal__'
        )

    def lastmod(self, obj):
        return obj.updated_at


class InternshipOpportunitySitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.85

    def items(self):
        from internships.models import InternshipOpportunity

        return InternshipOpportunity.objects.public()

    def lastmod(self, obj):
        return obj.updated_at




class PublishingIssueSitemap(Sitemap):
    """Journal archives and every issue that has published articles."""

    changefreq = 'monthly'
    priority = 0.6

    def items(self):
        from django.db.models import Max

        from publishing.models import Journal, PublicationRecord

        journals = without_own_address(Journal.objects.public()).filter(publications__is_published=True).distinct()
        entries = [('archive', j.slug, '', '', j.updated_at) for j in journals]
        issues = (
            without_own_address(PublicationRecord.objects.filter(is_published=True, journal__is_active=True), 'journal__')
            .values('journal__slug', 'volume', 'issue')
            .annotate(lastmod=Max('updated_at'))
            .order_by('journal__slug', 'volume', 'issue')
        )
        entries += [('issue', i['journal__slug'], i['volume'], i['issue'], i['lastmod']) for i in issues]
        return entries

    def location(self, item):
        from django.urls import reverse

        kind, slug, volume, issue, _ = item
        if kind == 'archive':
            return reverse('publishing:journal_archive', kwargs={'slug': slug})
        return reverse('publishing:journal_issue', kwargs={'slug': slug, 'volume': volume, 'issue': issue})

    def lastmod(self, item):
        return item[4]


class PublishingAuthorSitemap(Sitemap):
    """Authors with at least one published article (others have no public page)."""

    changefreq = 'monthly'
    priority = 0.5

    def items(self):
        from publishing.profiles import ensure_public_slug, public_author_profiles

        profiles = list(public_author_profiles().order_by('user__full_name'))
        for profile in profiles:
            ensure_public_slug(profile)
        return profiles

    def location(self, obj):
        from django.urls import reverse

        return reverse('publishing:public_author', kwargs={'slug': obj.public_slug})

    def lastmod(self, obj):
        return obj.updated_at


class InternProfileSitemap(Sitemap):
    """Accepted interns who keep their public page switched on."""

    changefreq = 'monthly'
    priority = 0.4

    def items(self):
        from internships.profiles import ensure_public_slug, public_intern_profiles

        profiles = list(public_intern_profiles().order_by('user__full_name'))
        for profile in profiles:
            ensure_public_slug(profile)
        return profiles

    def location(self, obj):
        from django.urls import reverse

        return reverse('internships:public_intern', kwargs={'slug': obj.public_slug})

    def lastmod(self, obj):
        return obj.updated_at
