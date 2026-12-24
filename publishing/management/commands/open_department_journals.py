from django.core.management.base import BaseCommand

from publishing.department_journals import journals_in_the_way, open_department_journals


class Command(BaseCommand):
    help = 'Open the first journals of Agriculture, Transport and Tourism. A journal that exists is not changed.'

    def handle(self, *args, **options):
        created = open_department_journals()
        for journal in created:
            self.stdout.write(f'{journal.code}  {journal.title}')
        for journal in journals_in_the_way():
            self.stdout.write(self.style.WARNING(f'Left as it is, because the address exists already: {journal.code}  {journal.slug}'))
        self.stdout.write(self.style.SUCCESS(f'{len(created)} journals opened.'))
