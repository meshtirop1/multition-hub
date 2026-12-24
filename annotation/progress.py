"""How far the work is, in counts: all of them for staff, and fewer for the client."""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Count, Q

from annotation.models import AnnotationProject, Batch, Item

_S, _U = Item.Status, Item.Use


def batches_with_counts(project: AnnotationProject):
    """The batches of a project, newest first, with their numbers. One query for all of them."""
    known = Q(items__status=_S.DONE) & ~Q(items__use=_U.WORK)
    return project.batches.order_by('-number').annotate(
        preparing=Count('items', filter=Q(items__status=_S.PREPARING)),
        usable=Count('items', filter=~Q(items__status__in=(_S.REFUSED, _S.WITHDRAWN))),
        work=Count('items', filter=Q(items__use=_U.WORK) & ~Q(items__status__in=(_S.REFUSED, _S.WITHDRAWN))),
        work_done=Count('items', filter=Q(items__use=_U.WORK, items__status=_S.DONE)),
        in_review=Count('items', filter=Q(items__status=_S.REVIEW)),
        tests=Count('items', filter=known & Q(items__use=_U.TEST)),
        hidden=Count('items', filter=known & Q(items__use=_U.HIDDEN)),
        refused=Count('items', filter=Q(items__status=_S.REFUSED)),
        withdrawn=Count('items', filter=Q(items__status=_S.WITHDRAWN)),
    )


@dataclass(frozen=True)
class ForClient:
    number: int
    status: str
    total: int
    done: int
    left_out: int


def for_client(batch) -> ForClient:
    """
    A batch from ``batches_with_counts`` as the client sees it.

    Items with a known answer are finished before the work begins. Counting them at once would tell how many checks
    there are, so they are spread over the work: the count moves with the ordinary items and ends at the total.
    """
    if batch.status == Batch.Status.DONE:
        done = batch.usable
    elif batch.status == Batch.Status.PREPARING or not batch.work:
        done = 0
    else:
        done = batch.usable * batch.work_done // batch.work
    return ForClient(
        batch.number, batch.get_status_display(), batch.usable, done, batch.refused + batch.withdrawn
    )
