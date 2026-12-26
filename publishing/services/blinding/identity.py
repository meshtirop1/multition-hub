"""Find the people behind a paper in a piece of text."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

HONORIFICS = {'dr', 'prof', 'professor', 'mr', 'mrs', 'ms', 'miss', 'eng', 'phd', 'md', 'msc', 'bsc', 'jr', 'sr'}
# What the submission page fills in when somebody leaves the institution empty.
NO_INSTITUTION = {'independent researcher', 'institution', 'department', 'example university'}
# The limits keep a long text without spaces from taking minutes.
EMAIL = r"(?<![a-z0-9._%+'-])[a-z0-9._%+'-]{1,64}@[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63}){1,8}"
ORCID = r'(?<!\d)\d{4}-\d{4}-\d{4}-\d{3}[\dx](?!\d)'
LETTER = r'[^\W\d_]'
# A PDF reads "Jane Mwangi" with a raised a or 1 behind it as "Jane Mwangia" or "Jane Mwangi1".
MASKS = {
    '[author]': rf'(?<!{LETTER})(?:%s)[a-h]?(?!{LETTER})',
    '[institution]': rf'(?<!{LETTER})[a-h]?(?:%s)(?!{LETTER})',
}


def fold(text: str) -> tuple[str, Sequence[int]]:
    """Text without accents, invisible characters and capitals, and where each letter came from."""
    if text.isascii():
        return text.lower(), range(len(text))
    letters, places = [], []
    for place, letter in enumerate(text):
        for part in unicodedata.normalize('NFKD', letter):
            if unicodedata.category(part) not in {'Mn', 'Cf'}:
                for low in part.casefold():
                    letters.append(low)
                    places.append(place)
    return ''.join(letters), places


def _name_patterns(name: str) -> tuple[list[str], list[str]]:
    """How a name is written: sure patterns, and patterns that count only when every word has a capital."""
    words = [word for word in re.findall(r"[^\W\d_]+", fold(name)[0]) if word not in HONORIFICS]
    if not words:
        return [], []
    if len(words) == 1:
        return ([re.escape(words[0])] if len(words[0]) > 3 else []), []
    first, *middle, last = words
    # Some PDFs lose the spaces.
    gap = r'[\W_]{0,3}'
    between = ''.join(f'(?:{word}{gap}|{word[0]}[\\W_]{{0,3}})?' for word in middle)
    initials = f'{first[0]}[\\W_]{{0,3}}{between}'
    after = ''.join(f'(?:[\\W_]{{0,3}}{word[0]})?' for word in middle)
    full = [f'{first}{gap}{between}{last}', f'{last}{gap}{first}' + (f'(?:{gap}(?:{"|".join(middle)}))*' if middle else '')]
    # The third one: the paper gives a name in the middle that the submission form does not have.
    short = [f'{initials}{last}', f'{last}{gap}{first[0]}{after}', f'{first}[\\W_]{{1,3}}(?:{LETTER}+[\\W_]{{1,3}}){{1,2}}{last}']
    return full, short


class Identity:
    """The authors of one paper: ``people`` are author rows, as objects or as dictionaries."""

    def __init__(self, people, submitter=None):
        full, short, places = set(), set(), set()
        for person in people:
            read = person.get if isinstance(person, dict) else lambda key, row=person: getattr(row, key, '')
            self._add_name(read('full_name') or '', full, short)
            self._add_place(read('affiliation') or '', places)
        if submitter is not None:
            self._add_name(submitter.full_name or '', full, short)
        self._sure = [('[email]', re.compile(EMAIL)), ('[ORCID iD]', re.compile(ORCID))]
        self._names = self._compile({'[author]': full, '[institution]': places})
        self._short = self._compile({'[author]': short})

    @staticmethod
    def _add_name(name: str, full: set, short: set) -> None:
        if '@' not in name:
            for known, patterns in zip((full, short), _name_patterns(name)):
                known.update(patterns)

    @staticmethod
    def _add_place(place: str, places: set) -> None:
        words = re.findall(r'[^\W_]+', fold(place)[0])
        if len(words) > 1 and ' '.join(words) not in NO_INSTITUTION:
            places.add(r'[\W_]{0,3}'.join(words))

    @staticmethod
    def _compile(words: dict) -> list:
        return [
            (mask, re.compile(MASKS[mask] % '|'.join(sorted(patterns, key=len, reverse=True)))) for mask, patterns in words.items() if patterns
        ]

    def spans(self, text: str, names: bool = True) -> list[tuple[int, int, str]]:
        """Where ``text`` tells who the authors are. ``names=False`` is for the list of references."""
        if len(text) < 4:
            return []
        folded, places = fold(text)
        found = []
        for mask, pattern in self._sure + (self._names if names else []):
            found += [(places[hit.start()], places[hit.end() - 1] + 1, mask) for hit in pattern.finditer(folded)]
        for mask, pattern in self._short if names else []:
            for hit in pattern.finditer(folded):
                start, end = places[hit.start()], places[hit.end() - 1] + 1
                # "a young patient" is not A. Young: initials and surnames have capitals.
                parts = re.findall(r'[^\W\d_]+', text[start:end])
                if all(part[0].isupper() for part in parts if fold(part)[0] not in {'van', 'von', 'de', 'der', 'da', 'bin', 'al', 'el'}):
                    found.append((start, end, mask))
        merged: list[tuple[int, int, str]] = []
        for start, end, mask in sorted(found):
            if merged and start < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]), merged[-1][2])
            else:
                merged.append((start, end, mask))
        return merged

    def redact(self, text: str, names: bool = True) -> str:
        for start, end, mask in reversed(self.spans(text, names)):
            text = text[:start] + mask + text[end:]
        return text
