"""
Take papers back out of a journal, if nothing changed there since the move. See docs/MOVING_RESEARCH_PAPERS.md.

Without --apply it changes nothing and shows what would happen.
"""

from django.core.management.base import BaseCommand, CommandError

from publishing.models import MovedSubmission
from research.management.commands.move_research_papers import active_person
from research.moving import CannotMove, changed_since, undo


class Command(BaseCommand):
    help = 'Undo the move of papers from the research desk into a journal.'

    def add_arguments(self, parser):
        parser.add_argument('--paper', required=True, action='append', metavar='CODE', help='The code on the research desk. Repeat it for more.')
        parser.add_argument('--by', metavar='ADDRESS', help='The account of the person who does this. Needed with --apply.')
        parser.add_argument('--apply', action='store_true', help='Undo the move. Without this, nothing changes.')

    def handle(self, *args, **options):
        codes = set(options['paper'])
        rows = {
            row.submission.submission_code: row
            for row in MovedSubmission.objects.filter(submission__submission_code__in=codes).select_related('submission', 'manuscript')
        }
        if codes - rows.keys():
            raise CommandError(f'These papers have not moved: {", ".join(sorted(codes - rows.keys()))}.')
        person = active_person(options['by']) if options['apply'] else None
        refused = 0
        for code, row in sorted(rows.items()):
            try:
                if person:
                    undo(row, person=person)
                    self.stdout.write(f'{code}: back on the research desk')
                    continue
                changed = changed_since(row)
                if changed:
                    raise CannotMove([f'it was changed in the journal since the move ({", ".join(changed)})'])
                self.stdout.write(f'{code}: can go back')
            except CannotMove as problem:
                refused += 1
                self.stdout.write(f'{code}: stays in the journal, because {problem}')
        if not person:
            self.stdout.write('Nothing was changed. Run it again with --apply and --by.')
        if refused:
            raise CommandError(f'{refused} cannot be undone. Only a backup from before the move brings these papers back.')
