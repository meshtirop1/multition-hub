"""Send article metadata to Crossref or check pending deposits from the command line.

    manage.py crossref_doi --status                 # connection summary and per-article DOI states
    manage.py crossref_doi --check                  # read Crossref's results for submitted deposits
    manage.py crossref_doi --deposit e20260001      # deposit (or update) one published article
    manage.py crossref_doi --xml e20260001          # print the deposit XML without sending it
"""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from publishing.models import PublicationRecord
from publishing.services import crossref


class Command(BaseCommand):
    help = 'Deposit article metadata with Crossref and check deposit results.'

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument('--status', action='store_true', help='Show the Crossref connection and DOI states.')
        group.add_argument('--check', action='store_true', help='Check results of submitted deposits.')
        group.add_argument('--deposit', metavar='ARTICLE_NUMBER', help='Deposit one published article.')
        group.add_argument('--xml', metavar='ARTICLE_NUMBER', help='Print the deposit XML for one article.')

    def _publication(self, article_number: str) -> PublicationRecord:
        publication = PublicationRecord.objects.select_related('journal', 'manuscript').filter(
            article_number__iexact=article_number
        ).first()
        if publication is None:
            raise CommandError(f'No publication with article number {article_number}.')
        return publication

    def handle(self, *args, **options):
        if options['status']:
            try:
                connection = crossref.get_connection()
                target = 'TEST system' if connection.is_test_system else 'LIVE system'
                self.stdout.write(f'Crossref: connected to the {target} ({connection.base_url}) as {connection.username}')
            except crossref.CrossrefNotConfigured as exc:
                self.stdout.write(f'Crossref: not connected. {exc}')
            for publication in PublicationRecord.objects.select_related('journal').order_by('article_number'):
                prefix = publication.journal.doi_prefix or '(no prefix)'
                self.stdout.write(
                    f'  {publication.article_number}  {publication.journal.code}  prefix={prefix}  '
                    f'{publication.get_doi_status_display()}  {publication.doi or "-"}'
                )
            return

        if options['check']:
            self.stdout.write(str(crossref.check_pending_deposits()))
            return

        if options['xml']:
            publication = self._publication(options['xml'])
            try:
                xml_bytes = crossref.build_deposit_xml(
                    publication,
                    batch_id=f'{publication.article_number}-preview',
                    timestamp=int(timezone.now().timestamp() * 1000),
                )
            except crossref.CrossrefNotConfigured as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(xml_bytes.decode('utf-8'))
            return

        result = crossref.deposit_publication(self._publication(options['deposit']))
        self.stdout.write(str({k: v for k, v in result.items() if k != 'history'}))
        if result.get('status') not in {'submitted'}:
            raise CommandError(result.get('reason') or result.get('error') or 'Deposit was not sent.')
