"""Annotators never learn who the client is, so nothing they read may name it."""

from __future__ import annotations

import re

from annotation.states import StepRefused


def _words(text: str) -> str:
    return ' '.join(re.findall(r'\w+', text.casefold()))


def names_the_client(text: str, engagement) -> bool:
    """
    Whether a text holds a name we know: the organization, the contact person, the address or the reference.

    It finds whole names only. A person still has to look, which is what the confirmed safeguard is for.
    """
    asked = engagement.request
    known = [asked.organization_name, asked.contact_name, asked.contact_email, asked.reference]
    if asked.organization_id:
        known.append(asked.organization.name)
    text = f' {_words(text)} '
    return any(len(name) >= 3 and f' {name} ' in text for name in map(_words, known))


def refuse_client_names(engagement, *texts: str) -> None:
    if any(names_the_client(text, engagement) for text in texts):
        raise StepRefused(
            'Annotators read this, so it must not name the client or its contact person. Please use neutral words.'
        )
