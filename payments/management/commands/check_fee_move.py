"""Shows what the move to fee rules will do. Run it before the migrations. It changes nothing."""

from django.core.management.base import BaseCommand

from internships.models import InternshipOpportunity, InternshipProgram
from publishing.models import Journal


class Command(BaseCommand):
    help = 'Lists the amounts that the migration payments 0003 copies into approved fee rules.'

    def handle(self, *args, **options):
        programmes = {
            pk: (amount, currency, name)
            for pk, name, amount, currency in InternshipProgram.objects.values_list(
                'pk', 'name', 'default_application_fee', 'fee_currency'
            )
        }
        self.stdout.write('Internship applications, by programme:')
        for amount, currency, name in programmes.values():
            self.stdout.write(f'  {currency} {amount}  {name}')
        self.stdout.write('Positions with another amount than their programme, which get their own rule:')
        rows = InternshipOpportunity.objects.values_list(
            'reference_number', 'title', 'program_id', 'application_fee_amount', 'application_fee_currency'
        )
        for reference, title, programme, amount, currency in rows:
            if programmes.get(programme, (None, None))[:2] != (amount, currency):
                self.stdout.write(f'  {currency} {amount}  {reference} {title}')
        self.stdout.write('Journals with an amount. Today nobody is charged automatically. After the migration they are:')
        found = False
        # Only columns that an older database has too. This runs before its migrations.
        for journal in Journal.objects.only(
            'title', 'fee_currency', 'submission_fee', 'publication_fee_apc'
        ).order_by('title'):
            if journal.submission_fee > 0 or journal.publication_fee_apc > 0:
                found = True
                self.stdout.write(
                    f'  {journal.title}: submission {journal.fee_currency} {journal.submission_fee}, '
                    f'publication {journal.fee_currency} {journal.publication_fee_apc}'
                )
        if not found:
            self.stdout.write('  None.')
