"""
A Word file for a blinded reviewer.

The copy is a new package: only the parts named in KEPT come over, so a place we have never heard of cannot leak.
Tracked changes are accepted, comments and notes of programs are left out, and what the text still says about
the authors is replaced.
"""

from __future__ import annotations

import io
import re

from docx.opc.constants import RELATIONSHIP_TYPE
from docx.opc.oxml import serialize_part_xml
from docx.opc.package import OpcPackage
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from lxml import etree

from publishing.services.verification_engine import InvalidDocxUploadError, open_docx_safely

from .errors import BlindingRefused
from .identity import Identity
from .pictures import EMF, JPEG, PNG, WMF, clean_picture
from .word_text import accept_changes, clean_marks, empty_page_edges, heading_styles, local, redact, remove_front_matter, remove_unused_notes

RELATIONSHIPS = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
WORD = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
# The last word of the relationship type, and where the part goes in the copy.
KEPT = {
    'styles': 'styles', 'numbering': 'numbering', 'fontTable': 'fontTable', 'settings': 'settings', 'theme': 'theme/theme',
    'footnotes': 'footnotes', 'endnotes': 'endnotes', 'header': 'header', 'footer': 'footer', 'image': 'media/image',
    'chart': 'charts/chart', 'diagramData': 'diagrams/data', 'diagramLayout': 'diagrams/layout',
    'diagramQuickStyle': 'diagrams/quickStyle', 'diagramColors': 'diagrams/colors', 'diagramDrawing': 'diagrams/drawing',
}
# These belong to the document without being mentioned in its text.
ALWAYS = {'styles', 'numbering', 'fontTable', 'settings', 'theme', 'footnotes', 'endnotes', 'diagramDrawing'}
OTHER_FILES = {'aFChunk', 'subDocument'}
SETTINGS = {
    'docVars', 'rsids', 'attachedTemplate', 'mailMerge', 'documentProtection', 'writeProtection', 'trackRevisions', 'docId',
    'hdrShapeDefaults', 'attachedSchema', 'schemaLibrary', 'smartTagType', 'saveThroughXslt',
}
MAX_TEXT = 40 * 1024 * 1024
ENDINGS = {JPEG: 'jpeg', PNG: 'png', EMF: 'emf', WMF: 'wmf'}


def blind_word(content: bytes, identity: Identity, title: str) -> bytes:
    """``title`` is what the author typed in the form: the title in the file goes away with the author lines."""
    try:
        document, _ = open_docx_safely(content)
        return _Copy(document.part, identity, title).write()
    except InvalidDocxUploadError as problem:
        raise BlindingRefused(str(problem)) from problem
    except BlindingRefused:
        raise
    except Exception as problem:
        raise BlindingRefused(
            'We cannot read this Word file well enough to remove personal details. Open it in your word processor, save it again as "Word Document (.docx)" and upload the new file.'
        ) from problem


class _Copy:
    def __init__(self, main, identity: Identity, title: str):
        self.main, self.identity = main, identity
        self.roots, self.links, self.kinds, self.size = {}, {}, {}, 0
        self._read(main, 'document')
        text = self.roots[main]
        styles = heading_styles(self._root('styles'))
        remove_front_matter(text, title, styles)
        for kind in ('footnotes', 'endnotes'):
            if self._root(kind) is not None:
                remove_unused_notes(text, self._root(kind), kind)
        for root in self.roots.values():
            redact(root, identity, styles)

    def _root(self, kind: str):
        return next((root for part, root in self.roots.items() if self.kinds[part] == kind), None)

    def _read(self, first, kind: str) -> None:
        waiting = [(first, kind)]
        while waiting:
            part, kind = waiting.pop()
            if part in self.kinds:
                continue
            self.kinds[part], self.links[part] = kind, {}
            if kind == 'image':
                continue
            blob = part.blob
            self.size += len(blob)
            if self.size > MAX_TEXT:
                raise BlindingRefused('The text of this Word file is too large to check for names. Move long tables to the supplementary file.')
            root = self.roots[part] = _parse(blob)
            if kind in ('header', 'footer'):
                empty_page_edges(root)
                continue
            for number, link in part.rels.items():
                name = link.reltype.rsplit('/', 1)[-1]
                if name in OTHER_FILES:
                    raise BlindingRefused('The Word file shows another file inside its text. Copy that text into the document itself and upload it again.')
                if link.is_external:
                    # Any other address can name the authors, or tell them who reads the paper.
                    if name == 'hyperlink' and re.match(r'https?://(?:dx\.)?doi\.org/', link.target_ref):
                        self.links[part][number] = link
                elif name in KEPT and not _is_vector_page(link.target_part):
                    self.links[part][number] = link
                    waiting.append((link.target_part, name))
            _drop_references(root, self.links[part])
            if kind == 'settings':
                _remove(root, SETTINGS)
            accept_changes(root)
            clean_marks(root)

    def write(self) -> bytes:
        package, made, waiting = OpcPackage(), {}, []

        def copy(source):
            if source not in made:
                kind, blob, content_type, ending = self.kinds[source], None, source.content_type, 'xml'
                if kind == 'image':
                    blob, content_type = clean_picture(source.blob)
                    ending = ENDINGS[content_type]
                    if content_type in (EMF, WMF):
                        self._refuse_names(blob)
                else:
                    blob = serialize_part_xml(self.roots[source])
                number = '' if source is self.main else 1 + sum(self.kinds[other] == kind for other in made)
                place = PackURI(f'/word/{KEPT.get(kind, "document")}{number}.{ending}')
                made[source] = Part(place, content_type, blob, package)
                waiting.append(source)
            return made[source]

        package.load_rel(RELATIONSHIP_TYPE.OFFICE_DOCUMENT, copy(self.main), 'rId1')
        while waiting:
            source = waiting.pop()
            used = _references(self.roots[source]) if source in self.roots else set()
            for number, link in self.links[source].items():
                name = link.reltype.rsplit('/', 1)[-1]
                if number in used or name in ALWAYS:
                    target = link.target_ref if link.is_external else copy(link.target_part)
                    made[source].load_rel(link.reltype, target, number, link.is_external)
        out = io.BytesIO()
        package.save(out)
        return out.getvalue()

    def _refuse_names(self, picture: bytes) -> None:
        for coding in ('latin-1', 'utf-16-le'):
            if self.identity.spans(picture.decode(coding, errors='replace')):
                raise BlindingRefused('A drawing in the Word file names an author. Save the drawing as a PNG picture without the name, put it in again and upload the file once more.')


def _is_vector_page(part) -> bool:
    """SVG pictures are small documents with text and links. Word always adds a plain picture next to them."""
    return 'svg' in part.content_type


def _parse(blob: bytes):
    safe = etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, remove_comments=True, remove_pis=True,
    )
    root = etree.fromstring(blob, safe)
    if root.getroottree().docinfo.doctype:
        raise ValueError('a document type is not allowed in a Word file')
    return root


def _references(root) -> set[str]:
    return {value for item in root.iter() for name, value in item.attrib.items() if name.startswith(RELATIONSHIPS)}


def _remove(root, names: set[str]) -> None:
    for item in [item for item in root.iter() if local(item) in names]:
        if item.getparent() is not None:
            item.getparent().remove(item)


def _drop_references(root, kept: dict) -> None:
    """What pointed to a part that stays behind must not point to nothing: Word would call the file damaged."""
    for item in list(root.iter()):
        for name, value in list(item.attrib.items()):
            if not name.startswith(RELATIONSHIPS) or value in kept or item.getparent() is None:
                continue
            if local(item) in ('blip', 'imagedata', 'fill', 'stroke', 'hyperlink'):
                del item.attrib[name]
            else:
                item.getparent().remove(item)
