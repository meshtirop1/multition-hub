"""Public RSS 2.0 feed for Multition Health Tech news and approved open-access papers.

Strictly excludes internal documents, private studies, drafts, and under-review manuscripts.
"""

from datetime import datetime, time

from django.contrib.syndication.views import Feed
from django.utils import timezone

from research.models import ManuscriptSubmission
from website.models import NewsArticle, SiteSettings


class PublicUpdatesFeed(Feed):
    link = '/insights/'

    def title(self):
        cfg = SiteSettings.load()
        return f'{cfg.company_name} - News & Approved Research Papers'

    def description(self):
        cfg = SiteSettings.load()
        return cfg.tagline

    def items(self):
        articles = list(NewsArticle.objects.public()[:12])
        papers = list(
            ManuscriptSubmission.objects.filter(
                status=ManuscriptSubmission.Status.PUBLISHED,
                published_at__isnull=False,
            )
            .exclude(moved_to__manuscript__status='retracted')
            .select_related('moved_to__manuscript__publication_record')
            .order_by('-published_at')[:12]
        )
        combined = []
        for art in articles:
            dt = timezone.make_aware(datetime.combine(art.published_at, time.min))
            combined.append(('article', dt, art))
        for paper in papers:
            dt = paper.published_at or paper.updated_at
            combined.append(('paper', dt, paper))
        combined.sort(key=lambda row: row[1], reverse=True)
        return combined[:20]

    def item_title(self, item):
        kind, _dt, obj = item
        if kind == 'paper':
            return f'[Approved Paper] {obj.title}'
        return obj.title

    def item_description(self, item):
        kind, _dt, obj = item
        if kind == 'paper':
            return obj.abstract[:400]
        return obj.summary

    def item_link(self, item):
        _kind, _dt, obj = item
        return obj.get_absolute_url()

    def item_pubdate(self, item):
        _kind, dt, _obj = item
        return dt

    def item_author_name(self, item):
        kind, _dt, obj = item
        if kind == 'paper':
            return obj.authors_text
        return obj.author_name
