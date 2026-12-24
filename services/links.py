"""
Links from the page of a client project to the work that other apps do for it.

``services`` imports none of these apps. An app with work inside a project calls ``register_links`` when it starts, and
its links are shown on the page of the staff (``desk``) or of the client (``client``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Link:
    url: str
    title: str
    text: str = ''


_builders: dict[str, list[Callable]] = {'desk': [], 'client': []}


def register_links(side: str, builder: Callable[[object, object], Iterable[Link]]) -> None:
    """``builder(person, engagement)`` gives only links that this person may open."""
    if builder not in _builders[side]:
        _builders[side].append(builder)


def links_for(side: str, person, engagement) -> list[Link]:
    return [link for builder in _builders[side] for link in builder(person, engagement)] if engagement else []
