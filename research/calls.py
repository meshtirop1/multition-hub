"""
Research calls and the journals that take their papers.

A call only invites. The paper itself is sent, reviewed, paid for and published in the journal of the call, by the
rules of that journal. The old amounts and the review mode on a call count only for papers that were sent to the
research desk before calls had a journal.
"""

from __future__ import annotations

from payments.fees import attach_journal_fees
from research.models import CallPaper, ResearchCall


def open_call(slug: str) -> ResearchCall | None:
    """An open call for papers. Calls for people have their own application form."""
    if not slug:
        return None
    return (
        ResearchCall.objects.filter(slug=slug, is_open=True, call_type=ResearchCall.CallType.ABSTRACT_CALL)
        .select_related('journal__division')
        .first()
    )


def journal_of(call: ResearchCall | None):
    """The journal to send a paper to, or None while there is none or it takes no papers."""
    journal = call.journal if call else None
    return journal if journal and journal.accepts_submissions else None


def attach_open_journals(calls) -> list[ResearchCall]:
    """Set ``call.open_journal``, with its fees, for the pages that list calls."""
    calls = list(calls)
    for call in calls:
        call.open_journal = journal_of(call) if call.call_type == ResearchCall.CallType.ABSTRACT_CALL else None
    attach_journal_fees([call.open_journal for call in calls if call.open_journal])
    return calls


def note_answer(paper, call: ResearchCall | None, *, sent: bool) -> None:
    """
    Remember which call a paper answers. A draft may still change its journal. Once it is sent to another journal
    than the one of the call, it does not answer the call.
    """
    if call is not None:
        CallPaper.objects.get_or_create(manuscript=paper, defaults={'call': call})
    if sent:
        CallPaper.objects.filter(manuscript=paper, call__journal__isnull=False).exclude(
            call__journal=paper.journal_id
        ).delete()


def call_of(paper) -> ResearchCall | None:
    return ResearchCall.objects.filter(papers__manuscript=paper).first()
