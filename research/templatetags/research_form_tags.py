"""Template helpers for accessible public research forms."""

from __future__ import annotations

from django import template

register = template.Library()


@register.filter
def render_res_field(field):
    """Render a bound form field with aria-describedby linking its help text and errors."""
    field_id = field.id_for_label or field.auto_id
    described_by = list(field.field.widget.attrs.get('aria-describedby', '').split())
    if field_id:
        if field.help_text:
            help_id = f'{field_id}_helptext'
            if help_id not in described_by:
                described_by.append(help_id)
        if field.errors:
            error_id = f'{field_id}_error'
            if error_id not in described_by:
                described_by.append(error_id)

    attrs = {}
    if described_by:
        attrs['aria-describedby'] = ' '.join(described_by)
    if field.errors:
        attrs['aria-invalid'] = 'true'
    return field.as_widget(attrs=attrs)
