"""
The text of a review copy for the reading help, and the check that it does not tell who wrote it.

Names are never removed here. A copy that holds one is refused as a whole, because a program that cuts out names
misses some. The check reads everything that is easy to read in the file: text, headers, notes, comments, descriptions
of pictures, links and file properties. Text inside a picture or an embedded file is not read, and is not sent.
"""

from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from xml.etree import ElementTree

from pypdf import PdfReader

from publishing.models import AuthorProfile, ManuscriptVersion
from publishing.services.blinding import BlindingRefused, review_copy_of
from publishing.services.lifecycle import scan_document_security_and_hidden_text
from publishing.services.verification_engine import open_docx_safely

MAX_PAGES = 250
MIN_WORDS = 100
OUR_NAME = 'multition'

EMAIL = re.compile(r'[^\s@<>()]+\s?@\s?[^\s@<>()]+\.[a-z]{2,}', re.IGNORECASE)
HYPHEN = '[-\u2010-\u2015\u2212]'
ORCID = re.compile(rf'(?<!\d)(?:\d{{4}}{HYPHEN}){{3}}\d{{3}}[\dX](?![\dA-Z])|orcid\.org', re.IGNORECASE)

# Surnames and first names that are also ordinary words of a paper, or methods and places named after people. Alone
# they say nothing about the author. Next to another name or initial of the same author they count.
ORDINARY = frozenset("""
    able abel adam adams adan alex alexander alice alpha amber amy andrew ann anna anne anthony april archer art
    arthur august author bacon baker ball bank banks barber baron bass batch bay bayes bean bear beck bell bench benjamin
    berry best beta bill bird bishop black blackwell bland blood bloom blue bond bonferroni booth bowl box boy brain
    branch bridge bright brook brooks brown brush buck bull burns bush butcher butler cage cambridge camp cannon care
    carpenter carter case cash castle cell chain chamber chance charity charles cherry chief child christian church clark
    class clay clear clinton close cloud coffee cohen cold cole columbia constant cook cooper copeland corn cotton cross
    crow crown cruise cure dale daniel dark data david dawn day dean diamond down drew driver duke early east edge
    edward elder elizabeth emma england english esther evans eve even ever faith fall farmer farrow favor field finch fine
    fish fisher flint flood flower floyd ford forest fork foster fox france francis frank franklin freeman french
    friedman frost fuller galaxy gamble garden gates gauss gay george german gibbs gift given glass gold golden good
    gospel grace grant graph graves gray great green grey grid ground grove guest guide gunn hall hand happiness hard
    hardy harvard hay hazard head heart heath hell henry high hill hodge hodgkin holiday holland home hood hook hope
    hopkins horn horton house hunt hunter ireland irish isaac israel jack jackson jacob james jane january jean john
    johns johnson jordan joseph joy joyce judge july june junior justice kaplan kelvin kendall kent kenya kenyan king
    kinsey knight knot lab lake lamb land lane large last law lawrence levene lewis light lily lincoln little lloyd
    lock london long lord love low lucky lynch major mann march margaret mark marsh martin mary mason master matthew may
    mayo mean meier mercy michael miles mill miller mills minor model monday moon moore more morning moss mount mountain
    myers nash nathan nation new newton nicholas night noble noel nora north norm normal nurse oak odd ohm olive oliver
    orange order oxford page paige palmer paris park parker parkinson parks part patience patient paul peace pearl
    pearson penny pepper percy peter phillips pike pilot place plant plate poisson pole pool poor pope porter post pound
    power prayer precious price pride prime prince prior probe prosper prudence purity queen quick rain randall rank ray
    read reader reed regina register rice rich richard river rivers robert robin robust roman root rose ross round rule
    rush russell ruth said saint salmon salt samuel sand sanger sarah savage schwartz scott sea seal sex shapiro sharp
    shell shepherd shield shoemaker short silver simon simple simpson singer skinner slaughter small smart smith snow
    solomon south spear spearman spencer spring stage stanley star steel stephen sterling stern steven stock stone
    storm street strong student study summer sun sunday sunny sweet swift table tailor taylor temple test thomas timothy
    tower town trust tukey turner ugandan union valentine vaughn victor victoria virginia wade wagner walk walker wall
    waller ward warner washington water waters watson wave weaver webb weber week welch well wells west whitney white
    whitman wilcoxon wild wiley william williams wilson winner winter wise wisdom wolf wood woods worth wright yates year
    young department institution independent researcher university hospital college none unknown anonymous test user
    editor reviewer name surname first second paper co corresponding dr prof professor phd msc md mr mrs ms sir
    van von der den del della dos das los las bin ibn abu
""".split())
# Affiliations that fit thousands of people.
ANYWHERE = frozenset({
    'department', 'institution', 'university', 'hospital', 'college', 'independent', 'independent researcher',
    'independent scholar', 'none', 'not applicable', 'self employed', 'private practice', 'school of medicine',
    'medical school', 'health sciences', 'public health', 'computer science',
})
LETTERS = str.maketrans({
    'ß': 'ss', 'ẞ': 'SS', 'ø': 'o', 'Ø': 'O', 'đ': 'd', 'Đ': 'D', 'ł': 'l', 'Ł': 'L', 'æ': 'ae', 'Æ': 'AE', 'œ': 'oe',
    'Œ': 'OE', 'þ': 'th', 'Þ': 'Th', 'ð': 'd', 'Ð': 'D', 'ı': 'i', 'ħ': 'h', 'Ħ': 'H', 'ə': 'e', 'ŋ': 'ng', 'Ŋ': 'Ng',
})
APOSTROPHES = re.compile("['`\u2018\u2019\u201b\u02bb\u02bc\u00b4\u2032]")


class CopyRefused(Exception):
    """This copy may not be sent. ``reason`` is a fixed word for the log of the server, never a part of the paper."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class Copy:
    text: str  # what would be sent
    everything: str  # that, and all the other words of the file


# ---- Reading the file ------------------------------------------------------------------------------------------------


def read_copy(raw: bytes) -> Copy:
    """The text of a Word or PDF file, told apart by its content, not by its name."""
    try:
        if raw[:4] == b'PK\x03\x04':
            copy, kind = _read_docx(raw), 'docx'
        elif raw[:1024].lstrip().startswith(b'%PDF'):
            copy, kind = _read_pdf(raw), 'pdf'
        else:
            raise CopyRefused('unknown file')
    except CopyRefused:
        raise
    except Exception:  # noqa: BLE001 - a broken file can fail in many ways, and none may be sent
        raise CopyRefused('unreadable file') from None
    if scan_document_security_and_hidden_text(raw, kind, copy.everything):
        raise CopyRefused('hidden text or an instruction to a program')
    return copy


def visible(text: str) -> str:
    """Without characters that nobody sees. They can hide an instruction or split a name."""
    return ''.join(
        char for char in text if char in '\n\t' or unicodedata.category(char) not in {'Cc', 'Cf', 'Cs', 'Co', 'Cn'}
    )


def _local(tag) -> str:
    return tag.rpartition('}')[2] if isinstance(tag, str) else ''


def _words_of(node) -> str:
    """The text of a paragraph. Word keeps text boxes twice, and deleted words under another name."""
    parts = []
    for child in node:
        name = _local(child.tag)
        if name == 't':
            parts.append(child.text or '')
        elif name in {'tab', 'br', 'cr'}:
            parts.append(' ')
        elif name == 'noBreakHyphen':
            parts.append('-')
        elif name == 'p':
            parts.append(f' {_words_of(child)} ')
        elif name not in {'Fallback', 'pPr', 'rPr'}:
            parts.append(_words_of(child))
    return ''.join(parts)


def _lines_of(node):
    for child in node:
        name = _local(child.tag)
        if name == 'p':
            yield ' '.join(_words_of(child).split())
        elif name == 'tbl':
            for row in child:
                if _local(row.tag) == 'tr':
                    cells = [' '.join(_lines_of(cell)) for cell in row if _local(cell.tag) in {'tc', 'sdt'}]
                    yield ' | '.join(cell.strip() for cell in cells)
        elif name != 'Fallback':
            yield from _lines_of(child)


def _read_docx(raw: bytes) -> Copy:
    document, unusual = open_docx_safely(raw)
    if unusual or document.part.partname != '/word/document.xml':
        raise CopyRefused('unreadable file')  # The search for hidden text would not see into this kind of file.
    lines = list(_lines_of(document.element.body))
    for kind in ('footnotes', 'endnotes'):
        for relation in document.part.rels.values():
            if not relation.is_external and relation.reltype.endswith(f'/{kind}'):
                lines += [f'[{kind.capitalize()}]', *_lines_of(_parse(relation.target_part.blob))]
    text = visible('\n'.join(line for line in lines if line))
    return Copy(text=text, everything=f'{text}\n{visible(_all_words(raw))}')


def _parse(data: bytes):
    if b'<!DOCTYPE' in data or b'<!ENTITY' in data:
        raise CopyRefused('unreadable file')
    return ElementTree.fromstring(data)


# Looks and settings of the document. Their words, such as the names of fonts, are not written by anybody.
LOOKS = re.compile(r'word/(styles|stylesWithEffects|fontTable|webSettings|numbering|theme/.*)\.xml$|\[Content_Types\]\.xml$', re.I)


def _all_words(raw: bytes) -> str:
    """Every word a person may have left in the file, also in places that no reader sees."""
    found = []
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for name in archive.namelist():
            if not name.lower().endswith(('.xml', '.rels')) or LOOKS.search(name):
                continue
            root = _parse(archive.read(name))
            for node in root.iter():
                if _local(node.tag) == 'p':
                    found.append(''.join(
                        part.text or '' for part in node.iter() if _local(part.tag) in {'t', 'delText', 'instrText'}
                    ))
                elif node.text and node.text.strip() and _local(node.tag) not in {'t', 'delText', 'instrText'}:
                    found.append(node.text)
                for key, value in node.attrib.items():
                    if _local(key) in {'author', 'descr', 'title', 'userId'} or (
                        _local(key) == 'Target' and node.get('TargetMode') == 'External'
                    ) or (_local(key) == 'name' and name.startswith('docProps/')):
                        found.append(value)
    return '\n'.join(found)


def _read_pdf(raw: bytes) -> Copy:
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        raise CopyRefused('locked file')
    if len(reader.pages) > MAX_PAGES:
        raise CopyRefused('too long')
    pages, hidden = [], [str(value) for value in (reader.metadata or {}).values()]
    about = reader.root_object.get('/Metadata')
    if about is not None:
        hidden.append(re.sub(r'<[^>]*>', ' ', about.get_object().get_data().decode('utf-8', 'replace')))
    for number, page in enumerate(reader.pages, start=1):
        pages.append(f'[Page {number}]\n{page.extract_text() or ""}')
        for note in page.get('/Annots') or ():
            note = note.get_object()
            hidden += [str(note[key]) for key in ('/T', '/Contents', '/TU') if key in note]
            action = note.get('/A')
            if action is not None and '/URI' in action.get_object():
                hidden.append(str(action.get_object()['/URI']))
    text = visible('\n'.join(pages))
    return Copy(text=text, everything=f'{text}\n{visible(chr(10).join(hidden))}')


# ---- Looking for the authors -----------------------------------------------------------------------------------------


def plain(text: str) -> str:
    """Without accents and apostrophes, and with everything but letters and digits as a space. Keeps capitals."""
    text = unicodedata.normalize('NFKD', APOSTROPHES.sub('', text).translate(LETTERS))
    text = ''.join(char for char in text if unicodedata.category(char) not in {'Mn', 'Cf'})
    return ' '.join(re.sub(r'[\W_]+', ' ', text).split())


def _other_spelling(text: str) -> str:
    """Mueller, Muller and Müller become the same."""
    return re.sub(r'(?<=[aou])e', '', text)


class _Haystack:
    def __init__(self, text: str):
        # A word that was broken at the end of a line is looked at in one piece too.
        broken = [''.join(parts) for parts in re.findall(r'(\w+)[-\u2010\u2011]\s+(\w+)', text)]
        self.cased = plain('\n'.join([text, *broken])).split()
        self.words = [word.casefold() for word in self.cased]
        self.line = f' {" ".join(self.words)} '
        self.other_line = _other_spelling(self.line)
        self.glued = ''.join(self.words)
        self.once = set(self.words)
        self.once_other = {_other_spelling(word) for word in self.once}

    def has_phrase(self, phrase: str) -> bool:
        return f' {phrase} ' in self.line or f' {_other_spelling(phrase)} ' in self.other_line

    def has_word(self, word: str) -> bool:
        return word in self.once or _other_spelling(word) in self.once_other


def _has_person(hay: _Haystack, full_name: str) -> bool:
    names = plain(full_name).casefold().split()
    long_names = [name for name in names if len(name) > 1]
    if not long_names:
        return False
    if len(long_names) > 1:
        orders = (long_names, long_names[::-1], [long_names[-1], *long_names[:-1]], [long_names[0], long_names[-1]])
        if any(hay.has_phrase(' '.join(order)) for order in orders):
            return True
        # Letters set apart, or no space at all, as in "J A N E  M W A N G I".
        if any(len(''.join(order)) >= 8 and ''.join(order) in hay.glued for order in orders):
            return True
    elif hay.has_word(long_names[0]):  # The whole name is one word, so that word is all there is to compare.
        return True
    initials = {name[0] for name in names}
    for name in long_names:
        if len(name) > 3 and name not in ORDINARY and _has_unusual_name(hay, name, initials):
            return True
    return _has_ordinary_name(hay, long_names, names)


def _has_unusual_name(hay: _Haystack, name: str, initials: set[str]) -> bool:
    if hay.has_word(name) or f'{name}s' in hay.once:
        return True
    # A name for an account or a file: jmwangi, mwangij, mwangi2024.
    for word in hay.once:
        if len(name) < len(word) <= len(name) + 6 and name in word:
            rest = word.replace(name, '', 1).strip('0123456789')
            if set(rest) <= initials and len(rest) <= 3 and (word.startswith(name) or word.rstrip('0123456789').endswith(name)):
                return True
    return False


def _has_ordinary_name(hay: _Haystack, long_names: list[str], names: list[str]) -> bool:
    """Young, Grace or Li: only next to another name or initial of the same person, or where a source is quoted."""
    if len(names) < 2:
        return False
    first_letters = ''.join(name[0] for name in names)
    wanted = {name for name in long_names if len(name) <= 3 or name in ORDINARY}

    def goes_with(name: str, index: int) -> bool:
        if not 0 <= index < len(hay.words):
            return False
        word = hay.words[index]
        if len(word) > 1 and word != name and word in long_names:
            return True
        others = [other[0] for other in names if other != name]
        return hay.cased[index].isupper() and len(word) <= 3 and word[0] in others and set(word) <= set(first_letters)

    for index, word in enumerate(hay.words):
        if word not in wanted or not hay.cased[index][0].isupper():
            continue
        if goes_with(word, index - 1) or goes_with(word, index + 1):
            return True
        between = hay.cased[index - 1] if index > 1 else ''
        if len(between) == 1 and between.isupper() and hay.words[index - 2] in long_names:
            return True  # Grace A. Hope
        if hay.words[index + 1:index + 3] == ['et', 'al']:
            return True
    return False


def _phrases(place: str, *, least_words: int) -> list[str]:
    """The parts of an affiliation that name one place, also as "Nairobi University" for "University of Nairobi"."""
    found = []
    whole = plain(place).casefold()
    for part in re.split(r'[,;()/|\n]|\s-\s', place):
        phrase = plain(part).casefold()
        phrase = phrase.removeprefix('the ')
        words = phrase.split()
        if not words or phrase in ANYWHERE:
            continue
        one_name = len(words) == 1 and words[0] not in ORDINARY and len(phrase) > 3 and (
            phrase == whole or (part.strip().isupper() and part.strip().isalpha())
        )
        if len(words) >= least_words or one_name:
            found.append(phrase)
            if words[:2] == ['university', 'of']:
                found.append(' '.join([*words[2:], 'university']))
            elif words[-1] == 'university':
                found.append(' '.join(['university', 'of', *words[:-1]]))
    return found


def _has_address(hay: _Haystack, email: str) -> bool:
    before, _, domain = email.casefold().partition('@')
    glued = plain(email).casefold().replace(' ', '')
    name = plain(before).casefold().replace(' ', '')
    return (len(glued) > 8 and glued in hay.glued) or (
        bool(domain) and len(name) > 4 and name not in ORDINARY and hay.has_word(name)
    )


def names_an_author(version: ManuscriptVersion, everything: str) -> bool:
    """Whether the file holds a name, address, ORCID iD or affiliation of anybody who wrote or uploaded the paper."""
    if EMAIL.search(everything) or ORCID.search(everything):
        return True  # Of whomever. In a copy without names there is no reason for one.
    paper = version.manuscript
    hay = _Haystack(everything)
    people = {person.pk: person for person in (paper.submitting_author, version.uploaded_by) if person}
    rows = [
        (row.full_name, row.email, row.orcid, row.affiliation, row.department) for row in paper.authors.all()
    ]
    profiles = {profile.user_id: profile for profile in AuthorProfile.objects.filter(user__in=people)}
    for pk, person in people.items():
        profile = profiles.get(pk)
        rows.append((
            person.full_name, person.email, *(
                (profile.orcid, profile.affiliation, profile.department) if profile else ('', '', '')
            ),
        ))
    for full_name, email, orcid, affiliation, department in rows:
        number = plain(orcid).casefold().replace(' ', '')[-16:]
        if _has_person(hay, full_name) or _has_address(hay, email) or (len(number) == 16 and number in hay.glued):
            return True
        places = [*_phrases(affiliation, least_words=2), *_phrases(department, least_words=3)]
        if any(hay.has_phrase(phrase) for phrase in places):
            return True
    return False


def names_the_journal(version: ManuscriptVersion, text: str) -> bool:
    """Whether the text that would be sent says where the paper was sent to."""
    paper, hay = version.manuscript, _Haystack(text)
    journal = paper.journal
    if plain(paper.manuscript_number).casefold().replace(' ', '') in hay.glued or OUR_NAME in hay.glued:
        return True
    titles = {plain(title).casefold() for title in (journal.title, journal.short_title) if len(title.split()) > 1}
    return any(hay.has_phrase(title) for title in titles) or (len(journal.code) > 4 and journal.code in hay.cased)


def text_to_send(version: ManuscriptVersion, *, longest: int) -> str:
    """The text of the copy without names, or ``CopyRefused``."""
    if not version.anonymized_review_file:
        raise CopyRefused('no copy without names')
    try:
        # The same cleaned file that a blinded reviewer gets, never the one that somebody uploaded.
        with review_copy_of(version).open('rb') as file:
            raw = file.read()
    except OSError:
        raise CopyRefused('unreadable file') from None
    except BlindingRefused:
        raise CopyRefused('not cleaned') from None
    copy = read_copy(raw)
    if len(copy.text) > longest:
        raise CopyRefused('too long')
    if len(copy.text.split()) < MIN_WORDS:
        raise CopyRefused('too little text')
    if names_an_author(version, copy.everything):
        raise CopyRefused('a name')
    if names_the_journal(version, copy.text):
        raise CopyRefused('our own name')
    return copy.text
