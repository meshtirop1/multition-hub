"""Real Word and PDF files for the blinding tests, with a different secret in every place that can name an author."""

from __future__ import annotations

import io
import re
import zipfile

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from PIL import Image, PngImagePlugin
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Text
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, TextStringObject
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

TITLE = 'Counting Leaves With Cameras'
AUTHOR = 'Jane Achieng Mwangi'
EMAIL = 'jane.mwangi@university.example'
SCIENCE = ('Forty plots were measured twice.', 'The error stayed below two leaves.')

# Where each secret sits. The last word is what a reader must not find.
WORD_SECRETS = {
    'author line': AUTHOR, 'author line of somebody not in the list': 'Okello', 'affiliation': 'Lakeside',
    'email': 'jane.mwangi', 'name in two runs of the text': 'Achieng',
    'header': 'HeaderPerson', 'footer': 'FooterPerson', 'footnote of the author line': 'FootnotePerson',
    'comment': 'CommentPerson', 'comment text': 'CommentWords', 'name of who inserted text': 'InsertPerson',
    'name of who deleted text': 'DeletePerson', 'deleted text': 'DeletedWords', 'name of who changed the format': 'FormatPerson',
    'core creator': 'CorePerson', 'core last editor': 'LastPerson', 'core title': 'CoreTitle', 'app company': 'CompanyPerson',
    'app manager': 'ManagerPerson', 'custom property': 'CustomPerson', 'custom xml': 'XmlPerson', 'thumbnail': 'ThumbPerson',
    'settings variable': 'VariablePerson', 'template path': 'TemplatePerson', 'people list': 'PeoplePerson',
    'mail link': 'MailPerson', 'picture metadata': 'ArtistPerson', 'picture name': 'PictureNamePerson',
    'field code': 'FieldPerson', 'hidden text': 'HiddenPerson', 'acknowledgement': 'ThankedPerson',
    'embedded file': 'EmbeddedPerson',
}
PDF_SECRETS = {
    'info author': 'InfoPerson', 'info title': 'InfoTitle', 'xmp': 'XmpPerson', 'annotation author': 'NotePerson',
    'annotation text': 'NoteWords', 'attachment': 'AttachedPerson', 'outline': 'OutlinePerson',
    'private data of the program': 'PiecePerson', 'picture metadata': 'ArtistPerson', 'metadata of a form': 'FormPerson',
}

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
RELS = 'http://schemas.openxmlformats.org/package/2006/relationships'


def picture(kind: str = 'PNG') -> bytes:
    out, image = io.BytesIO(), Image.new('RGB', (60, 40), 'green')
    if kind == 'PNG':
        notes = PngImagePlugin.PngInfo()
        notes.add_text('Author', 'ArtistPerson')
        image.save(out, 'PNG', pnginfo=notes)
    else:
        exif = Image.Exif()
        exif[315] = 'ArtistPerson'
        image.save(out, kind, exif=exif)
    return out.getvalue()


def _properties(kind: str, inner: str) -> bytes:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><Properties '
        f'xmlns="http://schemas.openxmlformats.org/officeDocument/2006/{kind}" '
        f'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">{inner}</Properties>'
    ).encode()


def word_file(*, heading: str = 'Abstract', first_section: str = 'Introduction') -> bytes:
    document = Document()
    document.add_paragraph(TITLE, style='Title')
    line = document.add_paragraph(f'{AUTHOR}, Peter Okello')
    line._p.append(parse_xml(f'<w:r {nsdecls("w")}><w:footnoteReference w:id="2"/></w:r>'))
    document.add_paragraph(f'Lakeside University, Kisumu. {EMAIL}')
    document.add_paragraph(heading, style='Heading 1')
    document.add_paragraph(SCIENCE[0])
    document.add_paragraph(first_section, style='Heading 1')
    split = document.add_paragraph('The camera was built by ')
    for piece in ('Jane Ach', 'ieng Mwa', 'ngi', ' in 2024.'):
        split.add_run(piece)
    document.add_paragraph().add_run().add_picture(io.BytesIO(picture()))
    document.add_paragraph(SCIENCE[1])
    body = document.element.body
    for xml in (
        '<w:p><w:commentRangeStart w:id="0"/><w:r><w:t>Leaves were counted.</w:t></w:r><w:commentRangeEnd w:id="0"/>'
        '<w:r><w:commentReference w:id="0"/></w:r></w:p>',
        '<w:p><w:pPr><w:pPrChange w:id="9" w:author="FormatPerson" w:date="2026-01-01T00:00:00Z"><w:pPr/></w:pPrChange></w:pPr>'
        '<w:ins w:id="7" w:author="InsertPerson" w:date="2026-01-01T00:00:00Z"><w:r><w:t>Inserted result stays.</w:t></w:r></w:ins>'
        '<w:del w:id="8" w:author="DeletePerson" w:date="2026-01-01T00:00:00Z"><w:r><w:delText>DeletedWords</w:delText></w:r></w:del></w:p>',
        '<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> ADDIN Library FieldPerson </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>(Smith, 2020)</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>',
        '<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>HiddenPerson</w:t></w:r></w:p>',
        f'<w:p><w:hyperlink r:id="rIdMail" xmlns:r="{R}"><w:r><w:t>Write to us</w:t></w:r></w:hyperlink></w:p>',
        '<w:p><w:r><w:pict xmlns:v="urn:schemas-microsoft-com:vml"><v:shape><v:textbox><w:txbxContent>'
        f'<w:p><w:r><w:t>{AUTHOR}</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></w:r></w:p>',
        f'<w:p><w:r><w:object xmlns:o="urn:schemas-microsoft-com:office:office"><o:OLEObject Type="Embed" ProgID="Excel.Sheet" '
        f'r:id="rIdSheet" xmlns:r="{R}"/></w:object></w:r></w:p>',
    ):
        body.insert(len(body) - 1, parse_xml(xml.replace('<w:p>', f'<w:p {nsdecls("w")}>', 1)))
    document.add_paragraph('Acknowledgements', style='Heading 1')
    document.add_paragraph('We thank ThankedPerson.')
    document.add_paragraph('References', style='Heading 1')
    document.add_paragraph('Mwangi, J. A. (2020). An older paper. Journal of Leaves, 4, 1 to 9.')
    section = document.sections[0]
    section.header.paragraphs[0].text = 'HeaderPerson et al.'
    section.footer.paragraphs[0].text = 'FooterPerson'
    document.core_properties.author = 'CorePerson'
    document.core_properties.last_modified_by = 'LastPerson'
    document.core_properties.title = 'CoreTitle'
    plain = io.BytesIO()
    document.save(plain)
    return _with_more_parts(plain.getvalue())


def _with_more_parts(plain: bytes) -> bytes:
    """The parts that Word writes and python-docx cannot make."""
    parts = {}
    with zipfile.ZipFile(io.BytesIO(plain)) as source:
        for name in source.namelist():
            parts[name] = source.read(name)
    office = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    main = 'application/vnd.openxmlformats-officedocument.wordprocessingml.'
    more = {
        'word/comments.xml': (f'{office}/comments', f'{main}comments+xml', (
            f'<w:comments xmlns:w="{W}"><w:comment w:id="0" w:author="CommentPerson" w:initials="CP"><w:p><w:r>'
            '<w:t>CommentWords</w:t></w:r></w:p></w:comment></w:comments>'
        )),
        'word/people.xml': ('http://schemas.microsoft.com/office/2011/relationships/people', f'{main}people+xml', (
            '<w15:people xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml"><w15:person w15:author="PeoplePerson"/></w15:people>'
        )),
        'word/footnotes.xml': (f'{office}/footnotes', f'{main}footnotes+xml', (
            f'<w:footnotes xmlns:w="{W}"><w:footnote w:id="2"><w:p><w:r><w:t>FootnotePerson is at the office.</w:t></w:r></w:p>'
            '</w:footnote></w:footnotes>'
        )),
        'word/embeddings/sheet.xlsx': (f'{office}/package', 'application/vnd.ms-excel', 'EmbeddedPerson'),
        'customXml/item1.xml': (f'{office}/customXml', 'application/xml', '<cover><author>XmlPerson</author></cover>'),
        'docProps/custom.xml': (f'{office}/custom-properties', 'application/vnd.openxmlformats-officedocument.custom-properties+xml', _properties(
            'custom-properties', '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="Owner"><vt:lpwstr>CustomPerson</vt:lpwstr></property>'
        ).decode()),
    }
    parts['docProps/app.xml'] = _properties(
        'extended-properties', '<Company>CompanyPerson</Company><Manager>ManagerPerson</Manager>'
    )
    if 'docProps/thumbnail.jpeg' not in parts:
        parts['docProps/thumbnail.jpeg'] = b''
        more['docProps/thumbnail.jpeg'] = ('http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail', 'image/jpeg', '')
    types, links, root = parts['[Content_Types].xml'].decode(), [], []
    for number, (name, (relation, content_type, text)) in enumerate(more.items()):
        parts[name] = text.encode()
        types = types.replace('</Types>', f'<Override PartName="/{name}" ContentType="{content_type}"/></Types>')
        target = root if name.startswith('docProps') else links
        path = name if name.startswith('docProps') else name.removeprefix('word/').replace('customXml', '../customXml')
        identifier = 'rIdSheet' if 'sheet' in name else f'rIdMore{number}'
        target.append(f'<Relationship Id="{identifier}" Type="{relation}" Target="{path}"/>')
    parts['docProps/thumbnail.jpeg'] = picture('JPEG').replace(b'ArtistPerson', b'ThumbPerson\0')
    links.append(f'<Relationship Id="rIdMail" Type="{office}/hyperlink" Target="mailto:MailPerson@x.example" TargetMode="External"/>')
    for name, extra in (('word/_rels/document.xml.rels', links), ('_rels/.rels', root)):
        parts[name] = parts[name].decode().replace('</Relationships>', ''.join(extra) + '</Relationships>').encode()
    parts['[Content_Types].xml'] = types.encode()
    settings = parts['word/settings.xml'].decode()
    parts['word/settings.xml'] = re.sub(
        '</w:settings>',
        f'<w:docVars><w:docVar w:name="Owner" w:val="VariablePerson"/></w:docVars><w:attachedTemplate r:id="rIdT" xmlns:r="{R}"/></w:settings>',
        settings,
    ).encode()
    parts['word/_rels/settings.xml.rels'] = (
        f'<Relationships xmlns="{RELS}"><Relationship Id="rIdT" Type="{office}/attachedTemplate" '
        'Target="file:///C:/Users/TemplatePerson/paper.dotx" TargetMode="External"/></Relationships>'
    ).encode()
    parts['word/document.xml'] = re.sub(rb'(<pic:cNvPr id="\d+" name=")[^"]*"', rb'\1PictureNamePerson.png"', parts['word/document.xml'])
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as target:
        for name, data in parts.items():
            target.writestr(name, data)
    return out.getvalue()


def change_parts(content: bytes, changes: dict) -> bytes:
    """The Word file with other bytes in some parts. A function gets the old bytes."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as source, zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as target:
        for name in dict.fromkeys([*source.namelist(), *changes]):
            change = changes.get(name)
            target.writestr(name, source.read(name) if change is None else change(source.read(name)) if callable(change) else change)
    return out.getvalue()


def pdf_file(*lines: str, password: str = '') -> bytes:
    """A PDF with ``lines`` as its text, or with two sentences of science, and a secret in every other place."""
    drawn = io.BytesIO()
    page = canvas.Canvas(drawn)
    for number, line in enumerate(lines or SCIENCE):
        page.drawString(72, 760 - 20 * number, line)
    page.drawImage(ImageReader(io.BytesIO(picture('JPEG'))), 72, 500)
    page.save()
    writer = PdfWriter()
    writer.append(PdfReader(drawn), import_outline=False)
    writer.add_metadata({'/Author': 'InfoPerson', '/Title': 'InfoTitle'})
    writer.xmp_metadata = (
        b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
        b'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" '
        b'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator><rdf:Seq><rdf:li>XmpPerson</rdf:li></rdf:Seq></dc:creator>'
        b'</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    )
    note = Text(rect=(50, 50, 80, 80), text='NoteWords')
    note[NameObject('/T')] = TextStringObject('NotePerson')
    writer.add_annotation(0, note)
    writer.add_attachment('AttachedPerson.txt', b'AttachedPerson')
    writer.add_outline_item('OutlinePerson', 0)
    first = writer.pages[0]
    first[NameObject('/PieceInfo')] = DictionaryObject({NameObject('/Word'): TextStringObject('PiecePerson')})
    metadata = DecodedStreamObject()
    metadata.set_data(b'<x>FormPerson</x>')
    for resource in first['/Resources']['/XObject'].values():
        resource.get_object()[NameObject('/Metadata')] = writer._add_object(metadata)
    first[NameObject('/B')] = ArrayObject()
    if password:
        writer.encrypt(password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def everything_in(content: bytes) -> bytes:
    """All a curious reader could find: every part unpacked, every string and stream of a PDF decoded."""
    found = [content]
    if content.startswith(b'PK'):
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            for name in archive.namelist():
                found += [name.encode(), everything_in(archive.read(name))]
                if name.endswith(('.xml', '.rels')):
                    # A name can be cut into several runs.
                    found.append(re.sub(rb'<[^>]+>', b'', archive.read(name)))
    elif content.startswith(b'%PDF'):
        reader = PdfReader(io.BytesIO(content))
        found += [str(reader.metadata).encode(), str(reader.trailer).encode()]
        for number in sorted({*reader.xref_objStm, *(number for rows in reader.xref.values() for number in rows)}):
            item = reader.get_object(number)
            found.append(str(item).encode())
            if hasattr(item, 'get_data'):
                found += [item._data if isinstance(item._data, bytes) else b'', item.get_data()]
        found += [page.extract_text().encode() for page in reader.pages]
    return b'\n'.join(found)
