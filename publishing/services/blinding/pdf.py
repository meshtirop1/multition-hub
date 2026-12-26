"""A PDF for a blinded reviewer: only the pages are copied, and a text that names an author is refused."""

from __future__ import annotations

import io
import re

from pypdf import PdfReader, PdfWriter
from pypdf.filters import ASCII85Decode, ASCIIHexDecode, FlateDecode
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    StreamObject,
    TextStringObject,
)

from .errors import BlindingRefused
from .identity import Identity
from .pictures import clean_jpeg, clean_jpeg2000

MAX_PAGES = 300
MAX_CONTENT = 200 * 1024 * 1024
PAGE = {
    '/Type', '/Parent', '/Resources', '/MediaBox', '/CropBox', '/BleedBox', '/TrimBox', '/ArtBox', '/Contents',
    '/Rotate', '/Group', '/UserUnit',
}
PICTURE = {
    '/Type', '/Subtype', '/Width', '/Height', '/ColorSpace', '/BitsPerComponent', '/Intent', '/ImageMask', '/Mask', '/Decode',
    '/Interpolate', '/SMask', '/SMaskInData', '/Matte', '/Filter', '/DecodeParms', '/Length',
}
FORM = {'/Type', '/Subtype', '/FormType', '/BBox', '/Matrix', '/Resources', '/Group', '/Filter', '/DecodeParms', '/Length'}
NOTES = {
    '/Metadata', '/PieceInfo', '/LastModified', '/StructParent', '/StructParents', '/AF', '/OPI', '/Ref', '/Usage', '/CreatorInfo',
    '/Alternates', '/AA', '/A', '/Annots', '/EmbeddedFiles', '/JavaScript', '/Author', '/Creator', '/Producer',
}
WRAPPERS = {'/ASCII85Decode': ASCII85Decode, '/ASCIIHexDecode': ASCIIHexDecode, '/FlateDecode': FlateDecode}
# Words for screen readers, kept inside the drawing of a page where no reader of the paper sees them.
UNSEEN = re.compile(rb'/(?:ActualText|Alt|E|Title|Author)\s*(?:\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]*>)', re.S)
REMARK = re.compile(rb'(?:(?<=[\r\n])|\A)[ \t]*%[^\r\n]*')
LIST = re.compile(r'^[\W\d_]*(?:references|bibliography|works cited|literature cited|reference list)\W*$', re.I)
AFTER_LIST = re.compile(r'^[\W\d_]*(?:appendix|appendices|supplementary|acknowledge?ments?|about the authors?|(?:author )?biograph)', re.I)


def blind_pdf(content: bytes, identity: Identity) -> bytes:
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise BlindingRefused('The PDF is protected with a password, so we cannot clean it. Save it without a password and upload it again.')
        if len(reader.pages) > MAX_PAGES:
            raise BlindingRefused(f'The PDF has more than {MAX_PAGES} pages, so we cannot check it for names. Move long appendices to the supplementary file.')
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page, excluded_keys=tuple(key for key in page if key not in PAGE))
        _clean_objects(writer)
        writer.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
        writer.metadata = None
        out = io.BytesIO()
        writer.write(out)
        cleaned = out.getvalue()
        # Read what the reviewer will read, not what came in.
        _refuse_names([page.extract_text() or '' for page in PdfReader(io.BytesIO(cleaned)).pages], identity)
        _refuse_names_outside_the_text(writer, identity)
    except BlindingRefused:
        raise
    except Exception as problem:
        raise BlindingRefused('We cannot read this PDF well enough to remove personal details. Export it again from your word processor and upload the new file.') from problem
    return cleaned


def _clean_objects(writer: PdfWriter) -> None:
    left = MAX_CONTENT
    for page in writer.pages:
        for part in _streams(_value(page, '/Contents')):
            left -= _clean_drawing(part)
            if left < 0:
                raise BlindingRefused('The pages of this PDF are too large to check. Save it with smaller drawings and upload it again.')
    for item in writer._objects:
        for part in _inside(item):
            if not isinstance(part, DictionaryObject):
                continue
            for key in NOTES & set(part):
                del part[key]
            if _value(part, '/Type') == '/OCG':
                part[NameObject('/Name')] = TextStringObject('Layer')
            if isinstance(part, StreamObject) and _value(part, '/Subtype') in ('/Image', '/Form'):
                is_picture = part['/Subtype'] == '/Image'
                for key in set(part) - (PICTURE if is_picture else FORM):
                    del part[key]
                if is_picture:
                    _clean_picture(part)
                else:
                    left -= _clean_drawing(part)
                    if left < 0:
                        raise BlindingRefused('The drawings in this PDF are too large to check. Save it with smaller drawings and upload it again.')


def _value(part: DictionaryObject, key: str):
    return part[key] if key in part else None


def _streams(contents) -> list:
    if isinstance(contents, ArrayObject):
        return [part.get_object() for part in contents]
    return [contents] if isinstance(contents, StreamObject) else []


def _inside(item):
    """The object and everything written directly in it. References are visited on their own."""
    waiting = [item]
    while waiting:
        part = waiting.pop()
        yield part
        if isinstance(part, DictionaryObject):
            waiting += dict.values(part)
        elif isinstance(part, ArrayObject):
            waiting += list.__iter__(part)


def _clean_drawing(stream: StreamObject) -> int:
    data = stream.get_data()
    cleaned = UNSEEN.sub(b'', data) if b'BDC' in data or b'DP' in data else data
    if not re.search(rb'\bBI\b', cleaned):
        # Pictures written into the drawing itself can hold any byte, also this one.
        cleaned = REMARK.sub(b'', cleaned)
    if cleaned != data:
        fresh = DecodedStreamObject()
        fresh.set_data(cleaned)
        packed = fresh.flate_encode()
        stream._data = packed._data
        stream[NameObject('/Filter')] = NameObject('/FlateDecode')
        stream.pop('/DecodeParms', None)
    stream.decoded_self = None
    return len(data)


def _clean_picture(picture: StreamObject) -> None:
    filters = _value(picture, '/Filter')
    filters = [str(name.get_object()) for name in filters] if isinstance(filters, ArrayObject) else [str(filters)]
    if filters[-1] not in ('/DCTDecode', '/JPXDecode'):
        return
    data = picture._data
    for name in filters[:-1]:
        data = WRAPPERS[name].decode(data)
    picture._data = (clean_jpeg if filters[-1] == '/DCTDecode' else clean_jpeg2000)(data)
    if len(filters) > 1:
        parameters = _value(picture, '/DecodeParms')
        picture[NameObject('/Filter')] = NameObject(filters[-1])
        if isinstance(parameters, ArrayObject) and isinstance(parameters[-1].get_object(), DictionaryObject):
            picture[NameObject('/DecodeParms')] = parameters[-1]
        else:
            picture.pop('/DecodeParms', None)


def _refuse_names(pages: list[str], identity: Identity) -> None:
    if sum(letter.isalpha() for page in pages for letter in page) < 20:
        raise BlindingRefused('We cannot find text in this PDF, so we cannot check it for names. Upload a PDF with real text instead of a scan, or a Word file.')
    in_list = False
    for number, page in enumerate(pages, start=1):
        outside, inside = [], []
        for line in page.splitlines():
            if LIST.match(line):
                in_list = True
            elif in_list and AFTER_LIST.match(line):
                in_list = False
            (inside if in_list else outside).append(line)
        for text, names in (('\n'.join(outside), True), ('\n'.join(inside), False)):
            found = identity.spans(text, names)
            if found:
                start, end, _ = found[0]
                words = ' '.join(text[start:end].split())
                raise BlindingRefused(
                    f'Page {number} of the PDF still shows "{words}", and reviewers of this journal must not learn who the authors are. '
                    'Remove author names, institutions, email addresses and ORCID iDs from an anonymized copy and upload that copy.'
                )


def _refuse_names_outside_the_text(writer: PdfWriter, identity: Identity) -> None:
    words = set()
    for item in writer._objects:
        for part in _inside(item):
            if isinstance(part, ByteStringObject):
                words.add(part.decode('latin-1'))
            elif isinstance(part, str):
                words.add(str(part))
    if any(identity.spans(word) for word in words):
        raise BlindingRefused('The PDF names an author in a place that readers do not see. Export it again from your word processor and upload the new file.')
