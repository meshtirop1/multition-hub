from django.core.management.base import BaseCommand

from website.public_texts import apply_new_texts, missing_sections


class Command(BaseCommand):
    help = 'Give the public pages their new default texts. A text that was edited in the admin is never touched.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='List the texts and change nothing.')

    def handle(self, *args, **options):
        names = apply_new_texts(save=not options['dry_run'])
        for name in names:
            self.stdout.write(name)
        for name in missing_sections():
            self.stdout.write(self.style.WARNING(f'Not on this site: {name}. Add it in the admin if you want it.'))
        verb = 'would change' if options['dry_run'] else 'changed'
        self.stdout.write(self.style.SUCCESS(f'{len(names)} texts {verb}.'))
