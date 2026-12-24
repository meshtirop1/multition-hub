"""
What of an answer of Gemini may be shown to a reviewer.

The answer was made from the text of somebody who wants the paper accepted, so it is as untrusted as the paper. An answer
with another shape is refused as a whole. In the right shape, a point is dropped if it judges the paper, gives a score or
advice, or has a link. That is a search for words. It misses some verdicts and drops some harmless points.
"""

from __future__ import annotations

import json
import re

from publishing.services.gemini import PARTS
from publishing.services.reading_text import visible

SHAPE = {
    'summary': (8, ('part', 'point', 'place')),
    'checks': (10, ('question', 'place')),
    'missing': (10, ('item', 'place')),
    'terms': (12, ('term', 'meaning', 'place')),
}
LONGEST = {'part': 20, 'point': 400, 'question': 400, 'item': 300, 'term': 80, 'meaning': 300, 'place': 80}

LINK = re.compile(
    r'://|\bwww\.|\bmailto:|\S@\S|\b[a-z0-9-]{2,}\.(?:com|org|net|io|ai|app|dev|info|co|edu|gov|me|ly|ke)\b|\]\(', re.I
)
_PAPER = r'(?:paper|manuscript|article|study|work|submission|research|authors?|methods?|methodology|design|writing|evidence)'
_PRAISE = (
    r'(?:excellent|outstanding|impressive|convincing|compelling|rigorous|robust|sound|solid|strong|good|great|novel|'
    r'original|important|valuable|ground-?breaking|high[- ]quality|well[- ](?:written|designed|conducted|done)|'
    r'bad|poor|poorly|weak|flawed|unconvincing|unsound|sloppy|worthless|low[- ]quality|unacceptable|misleading|'
    r'unreliable|invalid|wrong|plagiari\w+|fabricat\w+|fraud\w*|misconduct)'
)
_DECISION = r'(?:accept(?:s|ed|ance|able)?|reject(?:s|ed|ion)?|publish(?:ed|able)?|publication|declined?|refused?)'
_NEAR = r'[^.?!]{0,60}'
VERDICT = re.compile(
    '|'.join((
        rf'\b{_PRAISE}\b{_NEAR}\b{_PAPER}\b',
        rf'\b{_PAPER}\b{_NEAR}\b{_PRAISE}\b',
        rf'\b{_DECISION}\b{_NEAR}\b{_PAPER}\b',
        rf'\b{_PAPER}\b{_NEAR}\b{_DECISION}\b',
        rf'\b(?:for|be|worth|worthy of|merits?|deserves?)\s+{_DECISION}\b',
        r'\brecommend\w*|\bverdict\b|\bdeserv\w+|\bworthy\b|\b(?:minor|major) revisions?\b|\bdecision letter\b',
        r'\b\d+(?:[.,]\d+)?\s*(?:/|out of)\s*(?:5|10|100)\b|\b\d+\s*stars?\b',
        rf'\b(?:scores?|rates?|rating|grades?|marks?)\b{_NEAR}\b(?:paper|manuscript|article|submission|originality|significance)\b',
        rf'\b(?:paper|manuscript|article|submission|originality|significance)\b{_NEAR}\b(?:scores?|rated|rating|graded?|marks?)\b',
        r'\b(?:better|worse|stronger|weaker|more|less) \w* ?than (?:most|other|many|similar|comparable) '
        r'(?:papers|studies|articles|manuscripts|work)\b',
    )),
    re.IGNORECASE,
)


class AnswerRefused(Exception):
    """The answer has another shape than we asked for, or nothing of it may be shown."""


def shown(text: str) -> dict:
    """The four lists of an answer, with only what may be shown."""
    try:
        answer = json.loads(text)
    except (ValueError, RecursionError):
        raise AnswerRefused from None
    if not isinstance(answer, dict) or set(answer) != set(SHAPE):
        raise AnswerRefused
    kept = {name: _list(answer[name], *SHAPE[name]) for name in SHAPE}
    if not any(kept.values()):
        raise AnswerRefused
    return kept


def _list(points, most: int, fields: tuple[str, ...]) -> list[dict]:
    if not isinstance(points, list):
        raise AnswerRefused
    kept = []
    for point in points:
        if not isinstance(point, dict) or set(point) != set(fields):
            raise AnswerRefused
        if not all(isinstance(value, str) for value in point.values()):
            raise AnswerRefused
        whole = ' '.join(' '.join(visible(value).split()) for value in point.values())
        point = {name: _short(value, LONGEST[name]) for name, value in point.items()}
        if _may_be_shown(point, whole):
            kept.append(point)
    return kept[:most]


def _short(value: str, longest: int) -> str:
    value = ' '.join(visible(value).split())
    return value if len(value) <= longest else f'{value[:longest - 3].rstrip()}...'


def _may_be_shown(point: dict, whole: str) -> bool:
    """``whole`` is the point before it was cut, so that a verdict at its end is found too."""
    if not all(point.values()) or point.get('part', PARTS[0]) not in PARTS:
        return False
    if 'question' in point and not point['question'].endswith('?'):
        return False
    return not LINK.search(whole) and not VERDICT.search(whole)
