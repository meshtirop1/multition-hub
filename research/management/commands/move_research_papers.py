"""
Move published papers of the research desk into a journal. A person runs this by hand, after a backup.

Without --apply it changes nothing and shows what would happen. See docs/MOVING_RESEARCH_PAPERS.md.
"""

import csv
from io import StringIO

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from publishing.models import Journal
from research.models import ManuscriptSubmission
from research.moving import COLUMNS, CannotMove, Target, added_by_hand, draft_lines, move, read_authors, why_not


def active_person(address: str) -> User:
    person = User.objects.filter(email__iexact=address or '', is_active=True).first()
    if person is None:
        raise CommandError('Name the person who does this: --by with the address of an active account.')
    return person


class Command(BaseCommand):
    help = 'Show which papers of the research desk can move into a journal, and move them with --apply.'

    def add_arguments(self, parser):
        parser.add_argument('--journal', required=True, help='The code of the journal that takes the papers. There is no default.')
        parser.add_argument('--volume', required=True, help='The volume that takes the papers.')
        parser.add_argument('--issue', required=True, help='The issue that takes the papers.')
        parser.add_argument(
            '--exclude', required=True, action='append', metavar='CODE',
            help='A paper that must stay, such as a sample paper. Repeat it for more, or write "none".',
        )
        parser.add_argument('--authors', metavar='FILE', help=f'A CSV file with the columns {", ".join(COLUMNS)}.')
        parser.add_argument('--paper', action='append', metavar='CODE', help='Look at this paper only. Repeat it for more.')
        parser.add_argument(
            '--registered-doi', action='append', default=[], metavar='CODE',
            help='You have checked that the DOI of this paper is registered. Repeat it for more.',
        )
        parser.add_argument('--by', metavar='ADDRESS', help='The account of the person who moves the papers. Needed with --apply.')
        parser.add_argument('--apply', action='store_true', help='Move the papers. Without this, nothing changes.')

    def handle(self, *args, **options):
        journal = Journal.objects.public().filter(code__iexact=options['journal']).first()
        if journal is None:
            raise CommandError('There is no journal with this code and a public page.')
        volume, issue = options['volume'].strip(), options['issue'].strip()
        if not volume or not issue or '/' in volume + issue or max(len(volume), len(issue)) > 20:
            raise CommandError('Give the volume and the issue, up to 20 characters each and without a slash.')
        excluded = [] if options['exclude'] == ['none'] else options['exclude']
        target = Target(
            journal=journal,
            volume=volume,
            issue=issue,
            authors=self._authors(options['authors']),
            excluded=frozenset(excluded),
            registered_dois=frozenset(options['registered_doi']),
        )
        self._know(target.excluded | target.registered_dois | set(target.authors) | set(options['paper'] or ()))
        person = active_person(options['by']) if options['apply'] else None

        papers = ManuscriptSubmission.objects.select_related('moved_to__manuscript', 'corresponding_author')
        if options['paper']:
            papers = papers.filter(submission_code__in=options['paper'])
        self.stdout.write(f'Journal: {journal}, volume {volume}, issue {issue}')
        moved = stayed = before = 0
        drafts = []
        for paper in papers.order_by('submission_code'):
            code = paper.submission_code
            if getattr(paper, 'moved_to', None):
                before += 1
                self.stdout.write(f'{code}: moved before, now {paper.moved_to.manuscript.manuscript_number}')
                continue
            reasons = why_not(paper, target)
            if not reasons and person:
                try:
                    manuscript = move(paper, target, person=person).manuscript
                except CannotMove as problem:
                    reasons = problem.reasons
                except Exception as error:  # One paper must not stop the others, and its own copies are rolled back.
                    reasons = [f'an error stopped it: {type(error).__name__}: {error}']
                else:
                    self.stdout.write(f'{code}: moved, now {manuscript.manuscript_number} at {manuscript.publication_record.get_absolute_url()}')
            if reasons:
                stayed += 1
                self.stdout.write(f'{code}: stays, because {"; ".join(reasons)}')
                if paper.is_publicly_visible and code not in target.excluded and code not in target.authors:
                    drafts += draft_lines(paper)
                continue
            moved += 1
            if not person:
                self._show(paper, target)
        self.stdout.write(f'{"Moved" if person else "Can move"}: {moved}. Stay: {stayed}. Moved before: {before}.')
        if drafts:
            self._show_drafts(drafts)
        if not person:
            self.stdout.write('Nothing was changed. Make a backup, then run it again with --apply and --by.')

    def _authors(self, path):
        if not path:
            return {}
        try:
            with open(path, encoding='utf-8-sig', newline='') as file:
                return read_authors(file)
        except (OSError, UnicodeDecodeError, csv.Error) as error:
            raise CommandError(f'The authors file cannot be read: {error}') from error
        except ValidationError as error:
            raise CommandError(' '.join(error.messages)) from error

    def _know(self, codes):
        """A typing mistake in a code must not move a paper that was meant to stay."""
        known = ManuscriptSubmission.objects.filter(submission_code__in=codes).values_list('submission_code', flat=True)
        unknown = codes - set(known)
        if unknown:
            raise CommandError(f'There is no paper with the code {", ".join(sorted(unknown))}.')

    def _show(self, paper, target):
        authors = target.authors[paper.submission_code]
        self.stdout.write(f'{paper.submission_code}: can move. {paper.title}')
        self.stdout.write('  The old author text:')
        for line in paper.author_list():
            self.stdout.write(f'    {line}')
        self.stdout.write('  The authors file:')
        for author in authors:
            self.stdout.write(f'    {" | ".join(author.values())}')
        added = added_by_hand(paper, authors)
        if added:
            self.stdout.write(f'  Not in the old record, so check it: {", ".join(added)}')
        self.stdout.write(f'  Account of the author: {"yes" if paper.corresponding_author_id else "none"}')
        self.stdout.write(f'  DOI: {paper.public_doi or "none"}')

    def _show_drafts(self, drafts):
        lines = StringIO()
        writer = csv.writer(lines, lineterminator='\n')
        writer.writerows([COLUMNS, *drafts])
        self.stdout.write('\nLines to start the authors file with. Check each one and fill in what is empty:')
        self.stdout.write(lines.getvalue())
