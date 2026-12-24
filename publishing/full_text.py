"""The full text of a published paper for its public page, taken from the same record that its PDF is made from."""

from __future__ import annotations

# Used when a file could not be split into sections. That text may hold the title page, so only the PDF shows it.
_NOT_SPLIT = {'manuscript body', 'article content'}
_TEXT_BLOCKS = {'paragraph', 'subheading', 'caption', 'equation'}


def _text(value) -> str:
    return str(value).strip() if isinstance(value, (str, int, float)) else ''


def _table(block: dict) -> dict | None:
    rows = [
        [_text(cell) for cell in row] for row in block.get('rows') or [] if isinstance(row, list) and any(map(_text, row))
    ]
    if not rows:
        return None
    return {
        'kind': 'table', 'head': rows[0], 'rows': rows[1:],
        'caption': _text(block.get('caption')), 'footnote': _text(block.get('footnote')),
    }


def _block(block) -> dict | None:
    if not isinstance(block, dict):
        return None
    kind = block.get('type', 'paragraph')
    if kind == 'table':
        return _table(block)
    if kind == 'figure':
        caption = _text(block.get('caption'))
        return {'kind': 'figure', 'caption': caption} if caption else None
    text = _text(block.get('text'))
    if not text:
        return None
    return {'kind': kind if kind in _TEXT_BLOCKS else 'paragraph', 'text': text, 'number': _text(block.get('number'))}


def article_sections(publication) -> list[dict]:
    """
    Sections with a heading, an anchor and simple blocks. Empty when the page should show only the abstract.

    Every value is plain text. The template escapes it, so nothing an author wrote becomes HTML.
    """
    if publication.journal.open_access_model == 'subscription':
        return []
    sections = []
    for section in (publication.source_representation_json or {}).get('sections') or []:
        if not isinstance(section, dict):
            continue
        heading = _text(section.get('heading'))
        blocks = [found for found in map(_block, section.get('blocks') or []) if found]
        if heading and blocks and heading.lower() not in _NOT_SPLIT:
            sections.append({'anchor': f'section-{len(sections) + 1}', 'heading': heading, 'blocks': blocks})
    return sections


def word_count(sections: list[dict]) -> int:
    return sum(len(block.get('text', '').split()) for section in sections for block in section['blocks'])
