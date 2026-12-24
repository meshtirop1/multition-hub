from django import template
from django.utils.html import format_html

from services.access_rules import GRANT_REVIEWER, ids_with, is_client

register = template.Library()

GOOD = {'agreed', 'accepted', 'completed', 'paid', 'clean'}
WAITING = {'review', 'sent', 'quoted', 'delivered', 'changes', 'issued', 'waiting'}
BAD = {'declined', 'withdrawn', 'cancelled', 'refused', 'void', 'expired'}


@register.simple_tag
def status_badge(record, field: str = 'status'):
    """The status in words, with a colour that only repeats what the words say."""
    value = getattr(record, field)
    look = 'success' if value in GOOD else 'warning' if value in WAITING else 'danger' if value in BAD else 'muted'
    return format_html('<span class="badge badge-{}">{}</span>', look, getattr(record, f'get_{field}_display')())


@register.simple_tag(takes_context=True)
def has_colleagues_page(context) -> bool:
    return bool(ids_with(context['request'].user, GRANT_REVIEWER, 'client'))


@register.simple_tag
def money(amount, currency: str):
    return f'{currency} {amount:,.2f}'


@register.inclusion_tag('services/parts/step_form.html', takes_context=True)
def step_form(context, step: str, button: str, form=None, target='', summary: str = '', look: str = 'primary',
              label: str = ''):
    """
    One form that posts a step of the page. ``target`` is the milestone, delivery, quote or file it is about.

    A form that was sent with a mistake comes back from ``forms`` with what was typed. With a ``summary`` the
    form is folded until somebody opens it. A ``label`` says more than the button, for people who hear the page.
    """
    key = f'{step}-{target}' if target else step
    shown_again = context['forms'].get(key)
    form = shown_again or form
    if form is not None:
        form.auto_id = f'{key}-%s'
    return {
        'csrf_token': context.get('csrf_token'),
        'form': form,
        'key': key,
        'step': step,
        'target': target,
        'button': button,
        'summary': summary,
        'look': look,
        'label': label,
        'has_mistake': shown_again is not None,
    }


@register.filter
def is_service_client(person) -> bool:
    """For the menu: whether the client pages would open for this person."""
    return is_client(person)
