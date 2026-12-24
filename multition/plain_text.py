"""Names and titles are one line of letters that people can see."""

from __future__ import annotations

import re

from django.core.exceptions import ValidationError

CONTROL_CHARACTERS = re.compile(r'[\x00-\x1f\x7f-\x9f]')
# What an email program turns into a link by itself.
ADDRESS = re.compile(r'://|@|\bwww\.|\w\.(?:com|edu|gov|int|mil|net|org)\b', re.IGNORECASE)


def refuse_control_characters(text: str) -> None:
    """A validator for fields where somebody types a name or a title."""
    if CONTROL_CHARACTERS.search(text):
        raise ValidationError(
            'This has characters that cannot be seen, such as a tab or a line break. Take them out, or type it again.'
        )


def refuse_addresses(text: str) -> None:
    """A validator for the name of a person. Our emails greet people by name, so a name must never hold a link."""
    if ADDRESS.search(text):
        raise ValidationError('Type only a name here, without a web or email address.')


def one_line(text: str) -> str:
    """For files where a line break starts a new field."""
    return ' '.join(without_control_characters(text or '').split())


def ris_file(lines: list[str], end: str = '\n') -> str:
    """``TAG  - value`` lines, each value on one line, so that no value starts a field or a record of its own."""
    return ''.join(f'{line[:6]}{one_line(line[6:])}{end}' for line in lines)


def bibtex_text(text: str) -> str:
    """One line without the characters that end a BibTeX field."""
    return one_line(re.sub(r'[{}\\]', '', text or ''))


def without_control_characters(text: str) -> str:
    """For text that was saved earlier. A tab or a line break becomes a space, the others go."""
    return CONTROL_CHARACTERS.sub(lambda found: ' ' if found[0].isspace() else '', text)
