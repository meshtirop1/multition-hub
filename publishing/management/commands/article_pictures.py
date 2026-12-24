"""Make the pictures for the pages of articles that were published before their pages showed pictures."""

from django.core.management.base import BaseCommand

from publishing.models import PublicationRecord
from publishing.services.pictures import save_pictures


class Command(BaseCommand):
    help = 'Add the pictures to the pages of published articles that have none yet.'

    def handle(self, *args, **options):
        waiting = PublicationRecord.objects.filter(is_published=True, pictures=None).select_related('manuscript', 'journal')
        for publication in waiting:
            if made := save_pictures(publication):
                self.stdout.write(f'{publication.article_number}: {made}')
        self.stdout.write('Done.')
