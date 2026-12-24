"""Several forms on one page."""

from __future__ import annotations

from django.forms import BaseForm


def own_ids(**forms: BaseForm | None) -> dict[str, BaseForm | None]:
    """
    Template context in which every form has ids of its own: ``render(..., {**own_ids(task_form=a, note_form=b)})``.

    Two forms with a field of the same name would both use ``id_title``. A label of the second form would then
    point at the field of the first one. The names that are sent with the form do not change.
    """
    for name, form in forms.items():
        if form is not None:
            form.auto_id = f'id_{name}_%s'
    return forms
