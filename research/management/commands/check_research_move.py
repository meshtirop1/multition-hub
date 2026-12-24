"""
Count what the move of the research papers into the journals would meet. It only reads, and it prints numbers,
never a name, an address or a title, so the output can be sent to anybody who plans the move.
"""

from collections import Counter

from django.core.management.base import BaseCommand

from accounts.models import User
from publishing.models import Manuscript
from research.desk_rules import EMAIL, conflict, current_acceptance
from research.doi import is_invented
from research.models import FeeRule, ManuscriptSubmission, PaymentTransaction, Publication, ResearchCall
from research.paystack import is_fee_satisfied

SAMPLE_PAPER = 'MS-2026-001'


def authors_are_clear(text: str) -> bool:
    """Every line or part names one person: a name before the first comma or bracket, and exactly one address."""
    parts = [part.strip() for part in (text or '').replace(';', '\n').splitlines() if part.strip()]
    return bool(parts) and all(len(EMAIL.findall(part)) == 1 and '@' not in part.split(',')[0] for part in parts)


class Command(BaseCommand):
    help = 'Count the research papers, their accounts, authors, addresses, DOIs and open fees. Changes nothing.'

    def handle(self, *args, **options):
        papers = list(ManuscriptSubmission.objects.select_related('call', 'corresponding_author'))
        Status = ManuscriptSubmission.Status
        self.stdout.write(f'Papers in total: {len(papers)}')
        statuses = Counter(paper.status for paper in papers)
        for status, count in sorted(statuses.items()):
            self.stdout.write(f'  {status}: {count}')

        def count(label, rule, among=papers):
            self.stdout.write(f'{label}: {sum(1 for paper in among if rule(paper))}')

        known = {email.casefold() for email in User.objects.values_list('email', flat=True)}
        taken = set(Manuscript.objects.values_list('slug', flat=True))
        without = [paper for paper in papers if not paper.corresponding_author_id]
        approved = [paper for paper in papers if paper.status == Status.APPROVED]
        count('without an account', lambda paper: True, without)
        count('  of these, an account with the same address exists', lambda p: p.corresponding_email.casefold() in known, without)
        count('author list a person must read', lambda paper: not authors_are_clear(paper.authors_text))
        count('address already used by a journal paper', lambda paper: paper.slug in taken)
        count('invented DOI', lambda paper: is_invented(paper.doi))
        count('other DOI', lambda paper: bool(paper.public_doi))
        count('with a link to a PDF', lambda paper: bool(paper.pdf_url))
        count('open submission fee', lambda paper: paper.status == Status.FEE_PENDING)
        count('open publication fee', lambda p: not is_fee_satisfied(p, FeeRule.FeeType.PUBLICATION_FEE), approved)
        count('approved without a decision', lambda paper: not paper.editorial_decisions.exists(), approved)
        count('approved, but it cannot be published without a new decision', lambda paper: not current_acceptance(paper), approved)
        count('reviewed or decided by a person who may be an author', self._own_hands)
        payments = Counter(PaymentTransaction.objects.order_by().values_list('status', flat=True))
        self.stdout.write('payments: ' + (', '.join(f'{name} {number}' for name, number in sorted(payments.items())) or 'none'))
        self.stdout.write(f'open calls: {ResearchCall.objects.filter(is_open=True).count()}')
        invented = sum(is_invented(doi) for doi in Publication.objects.values_list('doi', flat=True))
        self.stdout.write(f'study publications with a DOI under 10.5555: {invented}')
        sample = any(paper.submission_code == SAMPLE_PAPER for paper in papers)
        self.stdout.write(f'sample paper: {"yes" if sample else "no"}')

    @staticmethod
    def _own_hands(paper) -> bool:
        people = [decision.editor for decision in paper.editorial_decisions.select_related('editor')]
        people += [review.reviewer for review in paper.peer_reviews.select_related('reviewer')]
        return any(conflict(person, paper) for person in people)
