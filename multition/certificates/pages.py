"""What the pages for issuing many certificates have in common in both portals. See templates/certificates/."""

from __future__ import annotations

from collections.abc import Callable

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404

from multition.certificates.batches import CertificateBatchItemBase, progress


def report(request, error: ValidationError) -> None:
    messages.error(request, ' '.join(error.messages))


def batch_id_from(request, model):
    """The id made for the preview. It stands in the form, so a damaged one is simply not found."""
    try:
        return model._meta.pk.clean((request.POST.get('batch_id') or '').strip(), None)
    except ValidationError:
        raise Http404('List not found.') from None


def retry(request, try_again: Callable[[], None]) -> None:
    try:
        with transaction.atomic():
            try_again()
    except ValidationError as error:
        report(request, error)
        return
    messages.info(request, 'We are trying the open ones again.')


def batch_context(
    batch, items, person: Callable, *, title: str, facts, zip_url: str, back_url: str, base_template: str,
    may_try_again: bool = True,
) -> dict:
    """``person(item)`` gives name, detail, number, state and the addresses for one line of the list."""
    items = list(items)
    numbers = progress(batch, items)
    colours = {
        CertificateBatchItemBase.Status.ISSUED: 'good',
        CertificateBatchItemBase.Status.LEFT_OUT: 'quiet',
        CertificateBatchItemBase.Status.FAILED: 'bad',
    }
    rows = []
    for item in items:
        row = person(item)
        # ``state`` is set when the certificate stopped being valid later.
        rows.append({**row, 'item': item, 'colour': 'bad' if row['state'] else colours.get(item.status, 'open')})
    return {
        'batch': batch,
        'title': title,
        'facts': facts,
        'numbers': numbers,
        'may_try_again': may_try_again and numbers['can_try_again'],
        'rows': rows,
        'zip_url': zip_url if numbers['issued'] else '',
        'back_url': back_url,
        'base_template': base_template,
    }
