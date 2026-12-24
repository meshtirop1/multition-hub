from django.contrib.sitemaps import Sitemap

from divisions.services import live_divisions


class DivisionSitemap(Sitemap):
    """Home page of every live division."""

    changefreq = 'weekly'
    priority = 0.95

    def items(self):
        return live_divisions()
