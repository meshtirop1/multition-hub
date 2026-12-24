"""
Who talks to whom in the publishing portal: one conversation for each review assignment, between that reviewer and the
editors who may handle the paper.

``conversations`` is the only rule about access. Pages, lists, unread numbers and emails all use it. It leaves out:

- anybody who wrote the paper, whatever their role, also a superuser
- every other reviewer of the paper, also when they are an editor of the journal and have not answered the invitation
"""

from __future__ import annotations

from django.db.models import Q
from django.urls import reverse

from accounts.access import NOTHING, allowed, role_holders
from accounts.audit import hide_events
from accounts.portals import PUBLISHING
from chat.channels import Channel, Heading, Seat, register_channel
from publishing.access_rules import HANDLE_PAPER, written_by
from publishing.models import Journal, Manuscript, PeerReview

AUDIT_TYPE = 'review_conversation'


def _not_declined_by(person) -> Q:
    """Papers this person reviews, has reviewed or is invited to review."""
    return Q(pk__in=PeerReview.objects.filter(reviewer=person).exclude(
        status=PeerReview.Status.DECLINED
    ).order_by().values('manuscript'))


def _papers(rule: Q):
    return Manuscript.objects.filter(rule).order_by().values('pk')


def _handled(person, **options):
    return allowed(person, HANDLE_PAPER, Manuscript.objects.exclude(_not_declined_by(person)), **options).order_by().values('pk')


def conversations(person):
    """The reviews whose conversation this person may open at this moment."""
    if not person or not person.is_authenticated or not person.is_active:
        return PeerReview.objects.none()
    return PeerReview.objects.filter(
        Q(reviewer=person) | Q(manuscript__in=_handled(person))
    ).exclude(manuscript__in=_papers(written_by(person)))


def own_conversations(person):
    """
    Without those a superuser could open only because they are a superuser: they handle the paper, invited the
    reviewer, or have a role in the journal.
    """
    mine = Q(reviewer=person) | Q(manuscript__in=_handled(person, superuser_counts=False))
    if person.is_superuser:
        mine |= Q(manuscript__assigned_editor=person) | Q(assigned_by=person)
    return conversations(person).filter(mine)


class ReviewChannel(Channel):
    portal = PUBLISHING
    model = PeerReview
    frame = 'publishing/base_portal.html'
    mail_prefix = 'Multition Academic Publishing'
    # Starts like the other events of a review, which are hidden from the authors of the paper.
    audit_action = 'publishing.review_chat'
    audit_type = AUDIT_TYPE
    closed_text = (
        'The review was declined or the paper is decided, so no more messages can be sent. You can still read the messages.'
    )
    open_rule = Q(
        status__in=(PeerReview.Status.ASSIGNED, PeerReview.Status.ACCEPTED, PeerReview.Status.COMPLETED),
        manuscript__status__in=Manuscript.UNDECIDED,
    )

    def seat(self, person, record_id) -> Seat | None:
        review = conversations(person).filter(pk=record_id).select_related('manuscript__journal', 'reviewer').first()
        if review is None:
            return None
        paper = review.manuscript
        heading = self.heading(person, review)
        if person.pk == review.reviewer_id:
            back = (
                (reverse('publishing:reviewer_evaluate', args=[review.pk]), 'Your review') if review.is_open
                else (reverse('publishing:reviewer_dashboard'), 'Your reviews')
            )
            hints = (
                'You and the editors of the journal read this. Nothing in this conversation goes to the authors.',
                'Do not write anything here that shows the authors who you are.',
            )
            passing_by = False
        else:
            back = reverse('publishing:editorial_manage', args=[paper.manuscript_number]), 'Page of the paper'
            hints = (
                'The reviewer and the editors who may handle the paper read this. The reviewer sees "Editor", not your '
                'name. Nothing in this conversation goes to the authors.',
                *(
                    ['The reviewer must not learn who wrote the paper. Do not name the authors or their institutions.']
                    if paper.journal.review_model == Journal.ReviewModel.DOUBLE_BLIND else []
                ),
            )
            passing_by = person.is_superuser and not own_conversations(person).filter(pk=review.pk).exists()
        return Seat(
            channel=self, person=person, record=review, title=heading.title, text=heading.text,
            is_open=review.status != PeerReview.Status.DECLINED and paper.status in Manuscript.UNDECIDED,
            back_url=back[0], back_label=back[1], hints=hints, passing_by=passing_by,
        )

    def mine(self, person):
        return own_conversations(person).select_related('manuscript', 'reviewer')

    def heading(self, person, record) -> Heading:
        paper = f'{record.manuscript.manuscript_number}: {record.manuscript.title}'
        if person.pk == record.reviewer_id:
            return Heading('The editors', paper)
        return Heading(f'{record.reviewer}, reviewer', f'{paper} (round {record.round_number})')

    def writer(self, viewer, record, author) -> str:
        if author is not None and author.pk == record.reviewer_id:
            return f'{author}, reviewer'
        if viewer.pk == record.reviewer_id:
            return 'Editor'
        return f'{author}, editor' if author is not None else 'Deleted account'

    def audience(self, record) -> list:
        """The reviewer, and the editor of the paper. Without one who may see it: the editors who may."""
        from publishing.permissions import editors_to_tell

        paper = record.manuscript
        people = self._who_may([record.reviewer], record)
        for editors in (lambda: editors_to_tell(paper), lambda: [record.assigned_by], lambda: role_holders(HANDLE_PAPER, paper)):
            if found := self._who_may(editors(), record):
                return [*people, *(editor for editor in found if editor not in people)]
        return people

    def _who_may(self, people, record) -> list:
        return [person for person in people if person and conversations(person).filter(pk=record.pk).exists()]

    def mail_topic(self, record) -> str:
        return f'review of paper {record.manuscript.manuscript_number}'

    def audit_details(self, record) -> dict:
        return {'manuscript': record.manuscript.manuscript_number}

    def menu(self, person) -> dict:
        from publishing.portal_views import _portal_nav_context

        return _portal_nav_context(person)


def hidden_audit_events(person) -> Q:
    """
    Reading the audit log does not lift a conflict of interest.

    Authors and other reviewers of a paper do not learn that a conversation exists. A refused visit stays in sight: it
    is recorded for any address, so it says nothing. The reviewer does not learn the name of an editor.
    """
    conflict = PeerReview.objects.filter(
        Q(manuscript__in=_papers(written_by(person))) | Q(manuscript__in=_papers(_not_declined_by(person)))
    ).exclude(reviewer=person)
    own = PeerReview.objects.filter(reviewer=person)
    return (_about(conflict) & ~Q(action=f'{ReviewChannel.audit_action}.refused')) | (_about(own) & ~Q(actor=person))


def _about(reviews) -> Q:
    ids = [str(pk) for pk in reviews.order_by().values_list('pk', flat=True)]
    if not ids:
        return NOTHING
    about = Q(resource_type=AUDIT_TYPE, resource_id__in=ids)
    for name in ids:
        about |= Q(resource_type='http_request', resource_id__contains=f'/messages/{name}/')
    return about


def register() -> None:
    register_channel(ReviewChannel())
    hide_events(hidden_audit_events)
