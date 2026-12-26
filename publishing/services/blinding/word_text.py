"""The text of a Word file: what goes away and what is replaced for a blinded reviewer."""

from __future__ import annotations

import re

from lxml import etree

from .errors import BlindingRefused
from .identity import Identity

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
NUMBER = r'^[\W\d_]*(?:[ivx]+\.\s*)?'
ABSTRACT = re.compile(
    NUMBER + r'(?:(?:structured |graphical )?a\s*b\s*s\s*t\s*r\s*a\s*c\s*t\b|(?:summary|r[\u00e9e]sum[\u00e9e]|resumen|ikisiri|muhtasari)\s*(?:$|[:.\u2013\u2014-]))',
    re.I,
)
FIRST_SECTION = re.compile(NUMBER + r'(?:introduction|background)\s*:?\s*$', re.I)
REFERENCES = re.compile(NUMBER + r'(?:references|bibliography|works cited|literature cited|reference list)\W*$', re.I)
ABOUT_AUTHORS = re.compile(
    NUMBER + r"(?:acknowled?ge?ments?|authors?['\u2019]?s?['\u2019]? (?:contributions?|information|details|notes?|biograph(?:y|ies))|contributions? of (?:the )?authors?"
    r"|credit (?:authorship|author)(?: contribution)?(?: statement)?|about the authors?|biograph(?:y|ies)|funding(?: (?:statement|sources?|information|support))?"
    r"|financial support|(?:declaration of |statement of )?(?:conflicts? of interests?|competing interests?)(?: statement)?|correspondence|corresponding authors?)"
    r"\s*(?P<text>[:.\u2013\u2014-].*)?$",
    re.I | re.S,
)
OTHER_SECTION = re.compile(
    NUMBER + r'(?:appendix|appendices|supplementary|data availability|ethics|abbreviations|introduction|background|materials and methods|methods|methodology'
    r'|results|discussion|conclusions?|limitations|keywords)\b.{0,60}$',
    re.I,
)
# Fields that print a name or the path of the file. All other fields keep the text they show.
PERSONAL_FIELDS = {
    'AUTHOR', 'LASTSAVEDBY', 'USERNAME', 'USERINITIALS', 'USERADDRESS', 'FILENAME', 'TEMPLATE', 'INFO', 'DOCPROPERTY', 'DOCVARIABLE',
}
REMOVED = {
    'del', 'moveFrom', 'moveFromRangeStart', 'moveFromRangeEnd', 'moveToRangeStart', 'moveToRangeEnd', 'commentRangeStart', 'commentRangeEnd',
    'commentReference', 'annotationRef', 'cellIns', 'cellDel', 'cellMerge', 'customXmlInsRangeStart', 'customXmlInsRangeEnd',
    'customXmlDelRangeStart', 'customXmlDelRangeEnd', 'customXmlMoveFromRangeStart', 'customXmlMoveFromRangeEnd', 'customXmlMoveToRangeStart',
    'customXmlMoveToRangeEnd', 'permStart', 'permEnd', 'proofErr', 'customXmlPr', 'smartTagPr', 'rsid',
}
UNWRAPPED = {'ins', 'moveTo', 'customXml', 'smartTag'}
CONTROL_NAMES = {'alias', 'tag', 'dataBinding', 'placeholder', 'docPartObj', 'docPartList'}
WHO_AND_WHEN = {'author', 'initials', 'date', 'dateUtc', 'userId', 'providerId', 'paraId', 'textId'}
MOST_TEXT_IN_FRONT, MOST_TEXT_ABOUT_AUTHORS = 60, 25


def local(item) -> str:
    return etree.QName(item).localname if isinstance(item.tag, str) else ''


def _is_word(item, names) -> bool:
    return isinstance(item.tag, str) and item.tag.startswith(W) and item.tag[len(W):] in names


def _take_out(item) -> None:
    if item.getparent() is not None:
        item.getparent().remove(item)


def _unwrap(item) -> None:
    parent = item.getparent()
    if parent is not None:
        place = parent.index(item)
        for child in list(item):
            parent.insert(place, child)
            place += 1
        parent.remove(item)


def accept_changes(root) -> None:
    for item in list(root.iter()):
        if _is_word(item, {'del'}) and local(item.getparent()) == 'trPr':
            _take_out(item.getparent().getparent())
        elif _is_word(item, REMOVED) or (local(item).endswith('Change') and item.tag.startswith(W)):
            _take_out(item)
        elif _is_word(item, UNWRAPPED) or (_is_word(item, {'hyperlink'}) and not any(local_name(name) in ('id', 'anchor') for name in item.attrib)):
            _unwrap(item)
    for table in list(root.iter(f'{W}tbl')):
        if table.find(f'.//{W}tr') is None:
            _take_out(table)


def local_name(attribute: str) -> str:
    return attribute.rsplit('}', 1)[-1]


def clean_marks(root) -> None:
    """Field codes, hidden text, names of controls and pictures, and who wrote what and when."""
    _flatten_fields(root)
    pictures = 0
    for item in list(root.iter()):
        name = local(item)
        if name == 'r' and _is_hidden(item):
            _take_out(item)
        elif name in CONTROL_NAMES and local(item.getparent()) == 'sdtPr':
            _take_out(item)
        elif name in ('docPr', 'cNvPr'):
            pictures += 1
            item.set('name', f'Picture {pictures}')
        for key, value in list(item.attrib.items()):
            word = local_name(key)
            if word in WHO_AND_WHEN and key.startswith('{') or word.startswith('rsid'):
                del item.attrib[key]
            elif word in ('descr', 'alt', 'title', 'href') and (word == 'href' or re.search(r'[\\/]|\.\w{2,4}$', value)):
                # Word writes the path of the picture on the author's computer here.
                del item.attrib[key]


def _is_hidden(run) -> bool:
    mark = run.find(f'{W}rPr/{W}vanish')
    return mark is not None and mark.get(f'{W}val', 'true') not in ('0', 'false', 'off')


def _flatten_fields(root) -> None:
    """The text of a field stays, its code goes: reference managers keep the whole library entry there."""
    open_fields: list[dict] = []
    for item in list(root.iter()):
        name = local(item)
        if name == 'fldSimple':
            _take_out(item) if _is_personal(item.get(f'{W}instr') or '') else _unwrap(item)
        elif name == 'fldChar':
            step = item.get(f'{W}fldCharType')
            if step == 'begin':
                open_fields.append({'code': '', 'shows': False})
            elif step == 'separate' and open_fields:
                open_fields[-1]['shows'] = True
            elif step == 'end' and open_fields:
                open_fields.pop()
            _take_out(item)
        elif name in ('instrText', 'delInstrText'):
            if open_fields:
                open_fields[-1]['code'] += item.text or ''
            _take_out(item)
        elif name == 't' and any(field['shows'] and _is_personal(field['code']) for field in open_fields):
            _take_out(item)


def _is_personal(code: str) -> bool:
    return code.split()[0].upper() in PERSONAL_FIELDS if code.split() else False


def empty_page_edges(root) -> None:
    """Headers and footers carry running author names and logos. Only the page number stays."""
    codes = ' '.join([item.get(f'{W}instr') or '' for item in root.iter(f'{W}fldSimple')] + [item.text or '' for item in root.iter(f'{W}instrText')])
    for child in list(root):
        root.remove(child)
    paragraph = etree.SubElement(root, f'{W}p')
    if re.search(r'\bPAGE\b', codes):
        field = etree.SubElement(paragraph, f'{W}fldSimple', {f'{W}instr': 'PAGE'})
        etree.SubElement(etree.SubElement(field, f'{W}r'), f'{W}t').text = '1'


def _own_text(paragraph) -> str:
    return ''.join(
        item.text or '' if local(item) == 't' else ' '
        for item in paragraph.iter(f'{W}t', f'{W}tab', f'{W}br') if next(item.iterancestors(f'{W}p'), None) is paragraph
    ).strip()


def _paragraph_with(text: str):
    paragraph = etree.Element(f'{W}p')
    run = etree.SubElement(paragraph, f'{W}r')
    look = etree.SubElement(run, f'{W}rPr')
    etree.SubElement(look, f'{W}b')
    etree.SubElement(look, f'{W}sz', {f'{W}val': '32'})
    etree.SubElement(run, f'{W}t').text = re.sub(r'[\x00-\x1f]+', ' ', text)
    return paragraph


def _take_out_block(block) -> None:
    """Remove a block, but keep the page layout that Word stores in the last paragraph of a section."""
    for layout in list(block.iter(f'{W}sectPr')):
        paragraph = etree.Element(f'{W}p')
        etree.SubElement(paragraph, f'{W}pPr').append(layout)
        block.addprevious(paragraph)
    _take_out(block)


def remove_front_matter(root, title: str, styles: set[str]) -> None:
    """Everything before the abstract goes, and the sections that thank or present people."""
    body = root.find(f'{W}body')
    paragraphs = list(body.iter(f'{W}p'))
    start = next((item for item in paragraphs if ABSTRACT.match(_own_text(item)) or FIRST_SECTION.match(_own_text(item))), None)
    if start is None:
        raise BlindingRefused(
            'We cannot find where the author lines end in this Word file. Put the heading "Abstract" on its own line before the abstract and upload the file again.'
        )
    before = paragraphs[:paragraphs.index(start)]
    if sum(bool(_own_text(item)) for item in before) > MOST_TEXT_IN_FRONT:
        raise BlindingRefused(
            'There is too much text before the abstract in this Word file. Keep only the title and the authors there, and upload the file again.'
        )
    around = {start, *start.iterancestors()}
    top = next(item for item in around if item.getparent() is body)
    for block in list(body)[:body.index(top)]:
        _take_out_block(block)
    for paragraph in before:
        if paragraph not in around:
            for child in [child for child in paragraph if local(child) != 'pPr']:
                paragraph.remove(child)
    body.insert(0, _paragraph_with(title))
    _remove_sections_about_authors(body, styles)


def heading_styles(styles) -> set[str]:
    if styles is None:
        return set()
    found = set()
    for style in styles.iter(f'{W}style'):
        name = style.find(f'{W}name')
        if style.find(f'{W}pPr/{W}outlineLvl') is not None or (name is not None and (name.get(f'{W}val') or '').lower().startswith(('heading', 'title'))):
            found.add(style.get(f'{W}styleId'))
    return found


def _is_heading(block, styles: set[str]) -> bool:
    text = _own_text(block)
    if local(block) != 'p' or not text:
        return False
    style = block.find(f'{W}pPr/{W}pStyle')
    if (style is not None and style.get(f'{W}val') in styles) or block.find(f'{W}pPr/{W}outlineLvl') is not None:
        return True
    if REFERENCES.match(text) or OTHER_SECTION.match(text):
        return True
    runs = [run for run in block.iter(f'{W}r') if run.find(f'{W}t') is not None]
    return len(text) < 100 and not text.endswith('.') and all(run.find(f'{W}rPr/{W}b') is not None for run in runs)


def _remove_sections_about_authors(body, styles: set[str]) -> None:
    removing = removed = 0
    for block in list(body):
        if local(block) == 'sectPr':
            break
        text = _own_text(block) if local(block) == 'p' else ''
        about = ABOUT_AUTHORS.match(text)
        if about and about['text']:
            removing = 0
            _take_out_block(block)
        elif about:
            removing, removed = 1, 0
            _take_out_block(block)
        elif removing and _is_heading(block, styles):
            removing = 0
        elif removing:
            removed += bool(text)
            if removed > MOST_TEXT_ABOUT_AUTHORS:
                raise BlindingRefused(
                    'We cannot find where the section about the authors ends in this Word file. Use heading styles for all sections, or upload an anonymized copy without that section.'
                )
            _take_out_block(block)


def remove_unused_notes(text, notes, kind: str) -> None:
    """A note of an author line would stay in the file after the line is gone."""
    name = kind.removesuffix('s')
    used = {item.get(f'{W}id') for item in text.iter(f'{W}{name}Reference')}
    for note in list(notes):
        if note.get(f'{W}type') in (None, 'normal') and note.get(f'{W}id') not in used:
            notes.remove(note)


def redact(root, identity: Identity, styles: set[str]) -> None:
    listed = _references_list(root, styles)
    known: dict[str, str] = {}
    for item in root.iter():
        if local(item) == 'p':
            _redact_paragraph(item, identity, names=item not in listed)
        for key, value in item.attrib.items():
            if value not in known:
                known[value] = identity.redact(value)
            if known[value] != value:
                item.set(key, known[value])
        if item.text and local(item) != 't':
            item.text = identity.redact(item.text)


def _references_list(root, styles: set[str]) -> set:
    """Papers by the same authors stay in the list of references, as in any other paper."""
    body = root.find(f'{W}body')
    listed, inside = set(), False
    for block in body if body is not None else ():
        text = _own_text(block) if local(block) == 'p' else ''
        if REFERENCES.match(text):
            inside = True
        elif inside and _is_heading(block, styles):
            inside = False
        elif inside:
            listed.update(block.iter(f'{W}p'))
    return listed


def _redact_paragraph(paragraph, identity: Identity, names: bool) -> None:
    """A name is often cut into several pieces, so the paragraph is read as a whole."""
    pieces, text = [], ''
    for item in paragraph.iter():
        name = local(item)
        if name in ('t', 'tab', 'br', 'cr') and next((up for up in item.iterancestors() if local(up) == 'p'), None) is paragraph:
            if name == 't':
                pieces.append((len(text), item))
                text += item.text or ''
            else:
                text += ' '
    for start, end, mask in reversed(identity.spans(text, names)):
        for place, item in pieces:
            words = item.text or ''
            first, last = max(start - place, 0), min(end - place, len(words))
            if first < last:
                item.text = words[:first] + mask + words[last:]
                mask = ''
