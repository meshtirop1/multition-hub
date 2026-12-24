"""Which security incidents a person may see. An incident can show who did something on a page that is secret to them."""

from __future__ import annotations

from security_ops.models import SecurityIncident

_hidden = []


def hide_incidents(rule) -> None:
    """``rule(person)`` returns a ``Q`` with the incidents this person must not see."""
    if rule not in _hidden:
        _hidden.append(rule)


def incidents_visible_to(person):
    incidents = SecurityIncident.objects.all()
    for rule in _hidden:
        incidents = incidents.exclude(rule(person))
    return incidents
