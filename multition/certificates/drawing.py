"""
The drawing of every certificate: one A4 page across, with frame, signatures and a QR code to the check page.

The apps decide what a certificate says. This file only draws it.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass, field, replace
from functools import lru_cache
from html import escape, unescape
from pathlib import Path

import segno
from django.utils.html import strip_tags
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph

from multition.plain_text import CONTROL_CHARACTERS, without_control_characters

logger = logging.getLogger(__name__)

FONTS = Path(__file__).parent / 'fonts'
SLATE = colors.HexColor('#334155')
MUTED = colors.HexColor('#64748B')
CREAM = colors.HexColor('#FDFCF8')
SMALLEST = 6


@dataclass(frozen=True)
class Look:
    """Colours and names of the organisation that issues the certificate."""

    organization_name: str
    organization_subtitle: str
    primary: str = '#102D43'
    accent: str = '#159A9C'
    gold: str = '#B8933F'
    logo: object = None


@dataclass(frozen=True)
class Signatory:
    """
    ``image`` is a picture of the signature. Without one, ``in_ink`` writes the name in a slanted hand. Switch that
    off for somebody who has not signed: the line then stays empty.
    """

    name: str
    title: str
    image: object = None
    in_ink: bool = True


@dataclass(frozen=True)
class Page:
    """Everything that stands on one certificate. ``body`` is reportlab markup, so escape what people typed."""

    look: Look
    number: str
    heading: str
    recipient: str
    body: str
    strip: tuple[str, str]
    verify_url: str
    header: str
    signatories: tuple[Signatory, ...] = field(default=())
    lead_in: str = 'Proudly presented to'


def hex_color(value: str, fallback: str) -> colors.Color:
    try:
        return colors.HexColor(value or fallback)
    except Exception:
        return colors.HexColor(fallback)


@lru_cache(maxsize=1)
def _letters_of_our_font() -> frozenset[int]:
    """The built-in fonts of a PDF know only western European letters. This one also has those of Gikuyu or Yoruba."""
    regular = TTFont('CertificateSerif', FONTS / 'DejaVuSerif.ttf')
    bold = TTFont('CertificateSerif-Bold', FONTS / 'DejaVuSerif-Bold.ttf')
    pdfmetrics.registerFont(regular)
    pdfmetrics.registerFont(bold)
    # Without this, the words between <b> and </b> come out thin. The font has no slanted letters.
    pdfmetrics.registerFontFamily(
        'CertificateSerif', normal='CertificateSerif', bold='CertificateSerif-Bold',
        italic='CertificateSerif', boldItalic='CertificateSerif-Bold',
    )
    return frozenset(regular.face.charToGlyph) & frozenset(bold.face.charToGlyph)


def _fits_built_in_font(text: str) -> bool:
    try:
        text.encode('cp1252')
    except UnicodeEncodeError:
        return False
    return True


def can_print(text: str) -> bool:
    """Whether every letter of a name would come out. Otherwise the PDF would show a black square."""
    if CONTROL_CHARACTERS.search(text):
        return False
    return _fits_built_in_font(text) or all(ord(letter) in _letters_of_our_font() for letter in text)


def font_for(text: str, font: str) -> str:
    """``font``, or our own when ``font`` lacks a letter of the text."""
    if _fits_built_in_font(text) or not can_print(text):
        return font
    return 'CertificateSerif-Bold' if 'Bold' in font else 'CertificateSerif'


def _size_that_fits(text: str, font: str, size: float, width: float) -> float:
    needed = pdfmetrics.stringWidth(text, font, size)
    return size if needed <= width else size * width / needed


def _centred(c, x: float, y: float, text: str, font: str, size: float, width: float) -> None:
    """One centred line. A long one gets smaller letters, so that it stays inside the frame."""
    font = font_for(text, font)
    c.setFont(font, _size_that_fits(text, font, size, width))
    c.drawCentredString(x, y, text)


def _set_with_name(c, name: str, font: str, size: float, width: float, *, before: str = '', after: str = '') -> str:
    """
    Choose the font for a small line with the name of the organisation, and return the line.

    A long line gets smaller letters. When they would be too small to read, the end of the name is cut off, because
    the full name stands in the middle of the page. ``before`` and ``after`` always stay whole.
    """
    line, end = before + name + after, len(name)
    font = font_for(line, font)
    size = max(SMALLEST, _size_that_fits(line, font, size, width))
    c.setFont(font, size)
    while end and pdfmetrics.stringWidth(line, font, size) > width + 0.01:
        end -= 1
        line = f'{before}{name[:end].rstrip()}...{after}'
    return line


def draw_stylized_signature(c, x_center: float, y_base: float, name: str, ink_color) -> None:
    """The name in a slanted hand above a flourish, when no picture of a signature was uploaded."""
    c.saveState()
    c.setFillColor(ink_color)
    _centred(c, x_center, y_base + 0.35 * cm, name, 'Times-Italic', 16, 6.2 * cm)
    c.setStrokeColor(ink_color)
    c.setLineWidth(0.7)
    p = c.beginPath()
    p.moveTo(x_center - 2.4 * cm, y_base + 0.16 * cm)
    p.curveTo(
        x_center - 0.8 * cm,
        y_base + 0.30 * cm,
        x_center + 0.9 * cm,
        y_base + 0.04 * cm,
        x_center + 2.5 * cm,
        y_base + 0.22 * cm,
    )
    c.drawPath(p, stroke=1, fill=0)
    c.restoreState()


def try_draw_image_file(c, file_field, x: float, y: float, max_w: float, max_h: float) -> bool:
    if not file_field or not getattr(file_field, 'name', ''):
        return False
    try:
        file_field.open('rb')
        raw = file_field.read()
        file_field.close()
        img = ImageReader(io.BytesIO(raw))
        iw, ih = img.getSize()
        if iw <= 0 or ih <= 0:
            return False
        scale = min(max_w / iw, max_h / ih)
        w, h = iw * scale, ih * scale
        c.drawImage(img, x + (max_w - w) / 2, y + (max_h - h) / 2, width=w, height=h, mask='auto')
        return True
    except Exception:
        return False


def _draw_frame(c, look: Look, width: float, height: float, margin: float) -> None:
    primary, accent, gold = _colours(look)

    # Subtle archival parchment background
    c.setFillColor(CREAM)
    c.rect(0, 0, width, height, fill=1, stroke=0)

    # Top and bottom institutional accent bands
    c.setFillColor(primary)
    c.rect(0, height - 1.05 * cm, width, 1.05 * cm, fill=1, stroke=0)
    c.setFillColor(accent)
    c.rect(0, height - 1.22 * cm, width, 0.17 * cm, fill=1, stroke=0)
    c.setFillColor(primary)
    c.rect(0, 0, width, 0.55 * cm, fill=1, stroke=0)

    # Outer & inner certificate frames
    c.setStrokeColor(primary)
    c.setLineWidth(2.2)
    c.rect(margin, 0.95 * cm, width - 2 * margin, height - 2.65 * cm, fill=0, stroke=1)
    c.setStrokeColor(gold)
    c.setLineWidth(0.9)
    c.rect(margin + 0.22 * cm, 1.17 * cm, width - 2 * margin - 0.44 * cm, height - 3.09 * cm, fill=0, stroke=1)

    # Corner accents
    for cx, cy in (
        (margin + 0.22 * cm, height - 1.92 * cm),
        (width - margin - 0.22 * cm, height - 1.92 * cm),
        (margin + 0.22 * cm, 1.17 * cm),
        (width - margin - 0.22 * cm, 1.17 * cm),
    ):
        c.setFillColor(gold)
        c.circle(cx, cy, 0.14 * cm, fill=1, stroke=0)


def _colours(look: Look):
    return hex_color(look.primary, '#102D43'), hex_color(look.accent, '#159A9C'), hex_color(look.gold, '#B8933F')


def _draw_signatory(c, person: Signatory, x: float, y: float, primary) -> None:
    drawn = try_draw_image_file(c, person.image, x - 2.6 * cm, y + 0.1 * cm, 5.2 * cm, 1.25 * cm)
    if not drawn and person.in_ink:
        draw_stylized_signature(c, x, y, person.name, primary)
    c.setStrokeColor(primary)
    c.setLineWidth(0.9)
    c.line(x - 3.1 * cm, y, x + 3.1 * cm, y)
    c.setFillColor(primary)
    _centred(c, x, y - 0.45 * cm, person.name, 'Helvetica-Bold', 9.5, 7.4 * cm)
    c.setFillColor(MUTED)
    _centred(c, x, y - 0.85 * cm, person.title, 'Helvetica', 8.5, 7.4 * cm)


def _draw_qr(c, look: Look, url: str, x: float, y: float, size: float) -> None:
    primary, accent, _ = _colours(look)
    picture = io.BytesIO()
    segno.make(url, error='m').save(picture, kind='png', scale=4, border=1, dark='#102D43', light='#FFFFFF')
    picture.seek(0)
    c.setFillColor(colors.white)
    c.setStrokeColor(accent)
    c.setLineWidth(0.8)
    c.rect(x - 0.15 * cm, y - 0.15 * cm, size + 0.30 * cm, size + 0.30 * cm, fill=1, stroke=1)
    c.drawImage(ImageReader(picture), x, y, width=size, height=size)
    c.setFillColor(primary)
    c.setFont('Helvetica-Bold', 7)
    c.drawCentredString(x + size / 2, y - 0.45 * cm, 'SCAN TO VERIFY')


def _without_control_characters(page: Page) -> Page:
    clean = without_control_characters
    look = replace(
        page.look, organization_name=clean(page.look.organization_name),
        organization_subtitle=clean(page.look.organization_subtitle),
    )
    return replace(
        page, look=look, heading=clean(page.heading), recipient=clean(page.recipient), body=clean(page.body),
        header=clean(page.header), strip=tuple(clean(line) for line in page.strip),
        signatories=tuple(replace(person, name=clean(person.name), title=clean(person.title)) for person in page.signatories),
    )


def _citation(body: str, width: float) -> tuple[Paragraph, float]:
    """The text in the middle and its height. Damaged markup is printed as plain words instead of stopping the page."""
    style = ParagraphStyle(
        'CertBody', fontName=font_for(unescape(body), 'Times-Roman'), fontSize=12.5, leading=18.5, alignment=1, textColor=SLATE,
    )
    try:
        text = Paragraph(body, style)
        return text, text.wrap(width, 5.0 * cm)[1]
    except Exception:
        logger.warning('The markup of a certificate is damaged, so its text is printed without it.')
        text = Paragraph(escape(unescape(strip_tags(body))), style)
        return text, text.wrap(width, 5.0 * cm)[1]


def draw_certificate(page: Page) -> bytes:
    page = _without_control_characters(page)
    look = page.look
    primary, accent, gold = _colours(look)
    width, height = landscape(A4)
    margin = 1.35 * cm
    middle, inside = width / 2, width - 2 * margin - 1.4 * cm

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(width, height))
    c.setTitle(f'{page.heading} - {page.recipient}')
    c.setAuthor(look.organization_name)
    c.setSubject(f'Certificate {page.number}')
    _draw_frame(c, look, width, height, margin)

    # Header bar text
    c.setFillColor(colors.white)
    room = width - 2 * margin - 0.8 * cm - pdfmetrics.stringWidth(page.header, 'Helvetica', 8.5)
    c.drawString(
        margin, height - 0.72 * cm, _set_with_name(c, look.organization_name.upper(), 'Helvetica-Bold', 10, room)
    )
    c.setFont('Helvetica', 8.5)
    c.drawRightString(width - margin, height - 0.72 * cm, page.header)

    # Logo or institutional crest
    if not try_draw_image_file(c, look.logo, middle - 2.0 * cm, height - 3.65 * cm, 4.0 * cm, 1.35 * cm):
        c.setFillColor(primary)
        _centred(c, middle, height - 2.95 * cm, look.organization_name.upper(), 'Helvetica-Bold', 14, inside)
        c.setFillColor(accent)
        _centred(c, middle, height - 3.42 * cm, look.organization_subtitle.upper(), 'Helvetica-Bold', 8.5, inside)

    c.setFillColor(primary)
    _centred(c, middle, height - 5.15 * cm, page.heading.upper(), 'Times-Bold', 28, inside)
    c.setStrokeColor(gold)
    c.setLineWidth(1.4)
    c.line(middle - 5.2 * cm, height - 5.55 * cm, middle + 5.2 * cm, height - 5.55 * cm)

    # Lead-in & Recipient Full Name
    c.setFillColor(SLATE)
    c.setFont('Times-Italic', 13)
    c.drawCentredString(middle, height - 6.55 * cm, page.lead_in)
    c.setFillColor(primary)
    _centred(c, middle, height - 7.85 * cm, page.recipient, 'Times-Bold', 26, inside)
    c.setStrokeColor(accent)
    c.setLineWidth(1.0)
    c.line(middle - 6.8 * cm, height - 8.20 * cm, middle + 6.8 * cm, height - 8.20 * cm)

    # Citation
    para, ph = _citation(page.body, width - 7.2 * cm)
    para.drawOn(c, 3.6 * cm, height - 9.0 * cm - ph)

    # Two lines of facts
    strip_y = 6.25 * cm
    c.setFillColor(colors.HexColor('#F1F6FA'))
    c.setStrokeColor(colors.HexColor('#CBD5E1'))
    c.setLineWidth(0.6)
    c.roundRect(3.2 * cm, strip_y, width - 6.4 * cm, 1.3 * cm, 4, fill=1, stroke=1)
    c.setFillColor(primary)
    _centred(c, middle, strip_y + 0.78 * cm, page.strip[0], 'Helvetica-Bold', 8.5, width - 7.0 * cm)
    c.setFillColor(SLATE)
    _centred(c, middle, strip_y + 0.30 * cm, page.strip[1], 'Helvetica', 8.5, width - 7.0 * cm)

    for person, x in zip(page.signatories, (6.6 * cm, width - 9.8 * cm), strict=False):
        _draw_signatory(c, person, x, 3.25 * cm, primary)

    qr_size = 2.65 * cm
    _draw_qr(c, look, page.verify_url, width - margin - qr_size - 0.65 * cm, 2.15 * cm, qr_size)

    c.setFillColor(MUTED)
    c.setFont('Helvetica', 7.5)
    c.drawString(margin + 0.55 * cm, 1.45 * cm, f'Online Verification: {page.verify_url}')
    c.setFillColor(colors.white)
    c.drawCentredString(middle, 0.20 * cm, _set_with_name(
        c, look.organization_name, 'Helvetica', 7.5, width - 2 * margin,
        before='Issued by ', after=f'  |  Authentic Credential ID {page.number}',
    ))

    c.showPage()
    c.save()
    return buf.getvalue()
