"""A news feed for each journal. Bing, library services and reading apps use it to find new articles."""

from datetime import datetime, time

from django.contrib.syndication.views import Feed
from django.shortcuts import get_object_or_404
from django.utils import timezone

from multition.plain_text import one_line
from publishing.journal_sites import to_its_address
from publishing.models import Journal, PublicationRecord
from publishing.seo import shown_title

ARTICLES = 30


class JournalFeed(Feed):
    def __call__(self, request, slug):
        journal = get_object_or_404(Journal.objects.public(), slug=slug)
        return to_its_address(request, journal) or super().__call__(request, slug=slug)

    def get_object(self, request, slug):
        return Journal.objects.public().get(slug=slug)

    def title(self, journal):
        return journal.title

    def link(self, journal):
        return journal.get_absolute_url()

    def description(self, journal):
        return one_line(journal.description)

    def items(self, journal):
        return (
            PublicationRecord.objects.public().filter(journal=journal)
            .select_related('manuscript', 'journal')
            .prefetch_related('manuscript__authors')
            .order_by('-publication_date', '-published_at')[:ARTICLES]
        )

    def item_title(self, article):
        return one_line(shown_title(article))

    def item_description(self, article):
        return one_line(article.manuscript.abstract)

    def item_link(self, article):
        return article.get_absolute_url()

    def item_author_name(self, article):
        return one_line(', '.join(author.full_name for author in article.manuscript.credited_authors))

    def item_categories(self, article):
        return [one_line(word) for word in article.manuscript.keyword_list()]

    def item_pubdate(self, article):
        if article.publication_date:
            return timezone.make_aware(datetime.combine(article.publication_date, time.min))
        return article.published_at

    def item_updateddate(self, article):
        return article.updated_at
