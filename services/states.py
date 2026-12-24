"""
The steps of paid work: which status can follow which.

``move`` is the only way to change a status. It changes the row in one database statement that also checks the
old status, so when two people click at the same moment one of them wins and the other is refused.
"""

from __future__ import annotations

from django.db.models import Q
from django.utils import timezone

from services.models import Deliverable, Engagement, Milestone, Quote, ServiceInvoice, ServiceRequest

_R, _Q, _E, _M, _D, _I = (
    ServiceRequest.Status, Quote.Status, Engagement.Status, Milestone.Status, Deliverable.Answer, ServiceInvoice.Status
)

# For each new status, the statuses it can come from.
STEPS = {
    ServiceRequest: {
        _R.SCOPING: (_R.NEW, _R.QUOTED),  # Back from QUOTED when the quote is declined, withdrawn or too old.
        _R.QUOTED: (_R.SCOPING,),
        _R.AGREED: (_R.QUOTED,),
        _R.DECLINED: (_R.NEW, _R.SCOPING, _R.QUOTED),
        _R.WITHDRAWN: (_R.NEW, _R.SCOPING, _R.QUOTED),
    },
    Quote: {
        _Q.REVIEW: (_Q.DRAFT,),
        _Q.DRAFT: (_Q.REVIEW,),
        _Q.SENT: (_Q.REVIEW,),
        _Q.ACCEPTED: (_Q.SENT,),
        _Q.DECLINED: (_Q.SENT,),
        _Q.EXPIRED: (_Q.SENT,),
        _Q.REPLACED: (_Q.SENT,),
        _Q.WITHDRAWN: (_Q.DRAFT, _Q.REVIEW, _Q.SENT),
    },
    Engagement: {
        _E.COMPLETED: (_E.ACTIVE,),
        _E.CANCELLED: (_E.ACTIVE,),
    },
    Milestone: {
        _M.DELIVERED: (_M.PLANNED, _M.CHANGES),
        _M.CHANGES: (_M.DELIVERED,),
        _M.ACCEPTED: (_M.DELIVERED,),
        _M.CANCELLED: (_M.PLANNED, _M.DELIVERED, _M.CHANGES),
    },
    Deliverable: {
        _D.ACCEPTED: (_D.WAITING,),
        _D.CHANGES: (_D.WAITING,),
    },
    ServiceInvoice: {
        _I.PAID: (_I.ISSUED,),
        _I.WAIVED: (_I.ISSUED,),
        _I.VOID: (_I.ISSUED,),
        _I.REFUNDED: (_I.PAID,),
    },
}


class StepRefused(Exception):
    """The step is not possible now. The message is safe to show to the person."""


def _status_field(model) -> str:
    return 'answer' if model is Deliverable else 'status'


def can_move(record, to) -> bool:
    """For pages that show or hide a button. ``move`` checks again."""
    return getattr(record, _status_field(type(record))) in STEPS[type(record)].get(to, ())


def move(record, to, *, only_if: Q | None = None, **changes):
    """
    Give ``record`` its next status, with other fields in the same statement, or raise ``StepRefused``.

    ``only_if`` is a further condition the row must meet at that moment.
    """
    model = type(record)
    field = _status_field(model)
    if any(column.name == 'updated_at' for column in model._meta.concrete_fields):
        changes['updated_at'] = timezone.now()
    changes[field] = to
    rows = model._base_manager.filter(pk=record.pk, **{f'{field}__in': STEPS[model].get(to, ())})
    if only_if is not None:
        rows = rows.filter(only_if)
    changed = rows.update(**changes)
    record.refresh_from_db(fields=list(changes))
    if not changed:
        now = getattr(record, f'get_{field}_display')()
        raise StepRefused(f'This {model._meta.verbose_name} is at "{now}", so this step is not possible now.')
    return record
