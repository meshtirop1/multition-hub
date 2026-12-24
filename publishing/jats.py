"""
A published article as JATS XML, the format of PubMed Central, Europe PMC and most library services.

It is built from the record behind the page and the PDF, see ``publishing/full_text.py``. Without a full text on the
page the file holds only the details and the abstract. https://jats.nlm.nih.gov/publishing/1.3/
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from multition.plain_text import without_control_characters
from publishing.full_text import article_sections, word_count
from publishing.models import PublicationRecord
from publishing.seo import article_license_name, license_url, publisher_name
from publishing.services.crossref import PAGES_RE, normalize_orcid, split_name

XLINK = 'http://www.w3.org/1999/xlink'
XML_LANG = '{http://www.w3.org/XML/1998/namespace}lang'
# For systems that need a namespace around the article, such as OAI-PMH.
NAMESPACE = 'https://jats.nlm.nih.gov/ns/archiving/1.3/'
SCHEMA = 'https://jats.nlm.nih.gov/archiving/1.3/xsd/JATS-archivearticle1-3.xsd'
ET.register_namespace('jats13', NAMESPACE)
ET.register_namespace('xlink', XLINK)

_ARTICLE_TYPES = (('review', 'review-article'), ('case', 'case-report'), ('editorial', 'editorial'), ('letter', 'letter'))
_LINE = re.compile(r'\s+')


def _add(parent: ET.Element, tag: str, text='', **attributes) -> ET.Element:
    element = ET.SubElement(parent, tag, {name.replace('_', '-'): value for name, value in attributes.items() if value})
    text = _LINE.sub(' ', without_control_characters(str(text or ''))).strip()
    if text:
        element.text = text
    return element


def _date(parent: ET.Element, tag: str, day, **attributes) -> None:
    node = _add(parent, tag, **attributes)
    for name, value in (('day', f'{day.day:02d}'), ('month', f'{day.month:02d}'), ('year', day.year)):
        _add(node, name, value)


def _article_type(publication: PublicationRecord) -> str:
    kind = (publication.manuscript.article_type or '').lower()
    return next((name for word, name in _ARTICLE_TYPES if word in kind), 'research-article')


def _journal(front: ET.Element, publication: PublicationRecord) -> None:
    journal = publication.journal
    meta = _add(front, 'journal-meta')
    _add(meta, 'journal-id', journal.code, journal_id_type='publisher-id')
    titles = _add(meta, 'journal-title-group')
    _add(titles, 'journal-title', journal.title)
    if journal.short_title:
        _add(titles, 'abbrev-journal-title', journal.short_title, abbrev_type='publisher')
    for number, kind in ((journal.issn_electronic, 'electronic'), (journal.issn_print, 'print')):
        if number.strip():
            _add(meta, 'issn', number, publication_format=kind)
    _add(_add(meta, 'publisher'), 'publisher-name', publisher_name(publication))


def _authors(meta: ET.Element, authors) -> None:
    group = _add(meta, 'contrib-group')
    places: dict[tuple, str] = {}
    for author in authors:
        person = _add(group, 'contrib', contrib_type='author', corresp='yes' if author.is_corresponding else '')
        if orcid := normalize_orcid(author.orcid):
            _add(person, 'contrib-id', orcid, contrib_id_type='orcid')
        given, surname = split_name(author.full_name)
        name = _add(person, 'name')
        _add(name, 'surname', surname or author.full_name)
        if given:
            _add(name, 'given-names', given)
        # The same rule as the page: an address shows only when the page shows it too.
        if author.should_display_public_email and author.email:
            _add(person, 'email', author.email)
        place = (author.department, author.affiliation, author.city, author.country)
        if any(place):
            _add(person, 'xref', ref_type='aff', rid=places.setdefault(place, f'aff{len(places) + 1}'))
    for (department, affiliation, city, country), anchor in places.items():
        aff = _add(meta, 'aff', id=anchor)
        if department:
            _add(aff, 'institution', department, content_type='dept')
        if affiliation:
            _add(aff, 'institution', affiliation)
        if city:
            _add(aff, 'city', city)
        if country:
            _add(aff, 'country', country)


def _article(front: ET.Element, publication: PublicationRecord, address: str, pdf_address: str, words: int) -> None:
    paper = publication.manuscript
    meta = _add(front, 'article-meta')
    _add(meta, 'article-id', publication.article_number, pub_id_type='publisher-id')
    if publication.doi and publication.doi_status == PublicationRecord.DOIStatus.REGISTERED:
        _add(meta, 'article-id', publication.doi, pub_id_type='doi')
    if paper.article_type:
        group = _add(_add(meta, 'article-categories'), 'subj-group', subj_group_type='heading')
        _add(group, 'subject', paper.article_type)
    _add(_add(meta, 'title-group'), 'article-title', paper.title)
    if authors := list(paper.credited_authors):
        _authors(meta, authors)
    if publication.publication_date:
        _date(meta, 'pub-date', publication.publication_date, publication_format='electronic', date_type='pub')
    _add(meta, 'volume', publication.volume)
    _add(meta, 'issue', publication.issue)
    if pages := PAGES_RE.fullmatch(publication.page_range or ''):
        _add(meta, 'fpage', pages[1])
        if pages[2]:
            _add(meta, 'lpage', pages[2])
    else:
        _add(meta, 'elocation-id', publication.article_number)
    if paper.submitted_at or paper.accepted_at:
        history = _add(meta, 'history')
        for moment, kind in ((paper.submitted_at, 'received'), (paper.accepted_at, 'accepted')):
            if moment:
                _date(history, 'date', moment, date_type=kind)
    if licence := article_license_name(publication):
        rights = _add(meta, 'permissions')
        link = license_url(licence)
        node = _add(rights, 'license', **({f'{{{XLINK}}}href': link} if link else {}))
        _add(node, 'license-p', licence)
    _add(meta, 'self-uri', **{f'{{{XLINK}}}href': address})
    _add(meta, 'self-uri', content_type='pdf', **{f'{{{XLINK}}}href': pdf_address})
    _add(_add(meta, 'abstract'), 'p', paper.abstract)
    if keywords := paper.keyword_list():
        group = _add(meta, 'kwd-group', kwd_group_type='author')
        for keyword in keywords:
            _add(group, 'kwd', keyword)
    if words:
        _add(_add(meta, 'counts'), 'word-count', count=str(words))


def _table(section: ET.Element, block: dict, number: int) -> None:
    wrap = _add(section, 'table-wrap', id=f'table{number}')
    if block['caption']:
        _add(_add(wrap, 'caption'), 'p', block['caption'])
    table = _add(wrap, 'table')
    for part, cell, rows in (('thead', 'th', [block['head']]), ('tbody', 'td', block['rows'])):
        if rows:
            body = _add(table, part)
            for row in rows:
                line = _add(body, 'tr')
                for value in row:
                    _add(line, cell, value)
    if block['footnote']:
        _add(_add(_add(wrap, 'table-wrap-foot'), 'fn'), 'p', block['footnote'])


def _body(article: ET.Element, sections: list[dict], address: str) -> None:
    body = _add(article, 'body')
    tables = 0
    for found in sections:
        part = section = _add(body, 'sec', id=found['anchor'])
        _add(section, 'title', found['heading'])
        for block in found['blocks']:
            kind = block['kind']
            if kind == 'subheading':
                part = _add(section, 'sec')
                _add(part, 'title', block['text'])
            elif kind == 'table':
                tables += 1
                _table(part, block, tables)
            elif kind == 'figure':
                if picture := block['picture']:
                    figure = _add(part, 'fig', id=f'figure{picture.number}')
                    if block['caption']:
                        _add(_add(figure, 'caption'), 'p', block['caption'])
                    kind = 'jpeg' if picture.file.name.endswith('.jpg') else 'png'
                    # On every address of an article its pictures are below its page.
                    link = {f'{{{XLINK}}}href': f'{address}pictures/{picture.number}/'}
                    _add(figure, 'graphic', mimetype='image', mime_subtype=kind, **link)
                else:
                    _add(part, 'p', block['caption'])  # The picture itself is only in the PDF.
            elif kind == 'equation':
                formula = _add(part, 'disp-formula')
                if block['number']:
                    _add(formula, 'label', block['number'])
                _add(formula, 'tex-math' if '\\' in block['text'] else 'preformat', block['text'])
            else:
                _add(part, 'p', block['text'])


def article_element(publication: PublicationRecord, address: str, pdf_address: str) -> ET.Element:
    """The ``article`` element. The two addresses are those of the page and of the PDF."""
    sections = article_sections(publication)
    article = ET.Element('article', {'article-type': _article_type(publication), 'dtd-version': '1.3', XML_LANG: 'en'})
    front = _add(article, 'front')
    _journal(front, publication)
    _article(front, publication, address, pdf_address, word_count(sections))
    if publication.notice_type != PublicationRecord.NoticeType.NONE:
        notes = _add(_add(front, 'notes'), 'sec')
        _add(notes, 'title', publication.get_notice_type_display())
        _add(notes, 'p', publication.notice_text or 'See the page of the article.')
    if sections:
        _body(article, sections, address)
    back = _add(article, 'back')
    paper = publication.manuscript
    statements = _add(back, 'fn-group')
    for kind, text in (
        ('financial-disclosure', paper.funding_declaration), ('coi-statement', paper.coi_declaration),
        ('other', paper.ethical_approval_info), ('other', paper.data_availability_statement),
    ):
        if text.strip():
            _add(_add(statements, 'fn', fn_type=kind), 'p', text)
    if not len(statements):
        back.remove(statements)
    references = (publication.source_representation_json or {}).get('references') or []
    if written := [text for text in references if isinstance(text, str) and text.strip()]:
        listed = _add(back, 'ref-list')
        _add(listed, 'title', 'References')
        for position, text in enumerate(written, start=1):
            _add(_add(listed, 'ref', id=f'ref{position}'), 'mixed-citation', text)
    return article


def article_xml(publication: PublicationRecord, address: str, pdf_address: str) -> bytes:
    return ET.tostring(article_element(publication, address, pdf_address), encoding='utf-8', xml_declaration=True)
