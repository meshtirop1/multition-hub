"""Names and titles are one line of letters that people can see."""

from __future__ import annotations

import re

from django.core.exceptions import ValidationError

CONTROL_CHARACTERS = re.compile(r'[\x00-\x1f\x7f-\x9f]')


def refuse_control_characters(text: str) -> None:
    """A validator for fields where somebody types a name or a title."""
    if CONTROL_CHARACTERS.search(text):
        raise ValidationError(
            'This has characters that cannot be seen, such as a tab or a line break. Take them out, or type it again.'
        )


def without_control_characters(text: str) -> str:
    """For text that was saved earlier. A tab or a line break becomes a space, the others go."""
    return CONTROL_CHARACTERS.sub(lambda found: ' ' if found[0].isspace() else '', text)
