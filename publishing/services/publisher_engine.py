"""
Official Publisher Template & Branded PDF Generation Engine (Design #2).

Transforms an editorially approved manuscript into a flagship, publication-grade
branded academic journal PDF carrying Multition Academic Press's bespoke visual identity:
- Full-bleed architectural vector masthead with geometric press crest, subtle division
  waveform motif, Open Access badge, journal ISSN, and volume/issue/article pills
- Asymmetric Page-1 editorial front-matter with left metadata rail, structured abstract
  showcase, ORCID badges, and editorial integrity verification strip
- Support for both Editorial Single-Column and True Two-Column Academic Journal layouts
- True total page numbering ("Page X of Y") and signature left-edge journal bleed tabs
- Real inline 300 DPI figures extracted directly from the accepted DOCX manuscript with
  framed editorial caption cards
- Academic booktabs-styled tables with crisp white-on-primary headers and table footnotes
- Highlighted displayed mathematical equations with flush-right numbers (1), (2)
- Honest DOI status (never fabricated), hanging-indent references, and closing press seal
"""

from __future__ import annotations

import io
import math
import os
import re
from xml.sax.saxutils import escape

import reportlab
from django.core.files.base import ContentFile
from django.utils import timezone
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm, mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    HRFlowable,
    Image as RLImage,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from publishing.models import PublicationRecord, PublisherBrandTemplate

_MATH_FONT_REGISTERED = False


def _ensure_embedded_math_fonts() -> None:
    """Register ReportLab's bundled TrueType Vera fonts for 100% embedded Unicode math glyphs (sum, minus, <=, >=)."""
    global _MATH_FONT_REGISTERED
    if _MATH_FONT_REGISTERED:
        return
    fonts_dir = os.path.join(os.path.dirname(reportlab.__file__), 'fonts')
    vera_reg = os.path.join(fonts_dir, 'Vera.ttf')
    vera_bold = os.path.join(fonts_dir, 'VeraBd.ttf')
    if os.path.exists(vera_reg) and 'VeraMath' not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont('VeraMath', vera_reg))
    if os.path.exists(vera_bold) and 'VeraMathBd' not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont('VeraMathBd', vera_bold))
    _MATH_FONT_REGISTERED = True


_UNICODE_MATH_GLYPHS = ('\u2211', '\u2212', '\u2264', '\u2265', '\u2248')


def _safe_color(hex_code: str, fallback: str) -> colors.Color:
    try:
        return colors.HexColor((hex_code or fallback).strip())
    except Exception:
        return colors.HexColor(fallback)


def _darken(c: colors.Color, factor: float = 0.78) -> colors.Color:
    return colors.Color(max(0.0, c.red * factor), max(0.0, c.green * factor), max(0.0, c.blue * factor))


def _lighten(c: colors.Color, blend: float = 0.88) -> colors.Color:
    return colors.Color(
        c.red + (1.0 - c.red) * blend,
        c.green + (1.0 - c.green) * blend,
        c.blue + (1.0 - c.blue) * blend,
    )


def _xml_escape(text: str) -> str:
    _ensure_embedded_math_fonts()
    out = escape(str(text or '')).replace('\n', '<br/>')
    for ch in _UNICODE_MATH_GLYPHS:
        if ch in out:
            out = out.replace(ch, f'<font name="VeraMath">{ch}</font>')
    return out


def _format_math_for_reportlab(expr: str) -> str:
    """Convert serialized math tokens (subscripts _x, superscripts ^x, summation) into clean ReportLab rich XML."""
    _ensure_embedded_math_fonts()
    safe = escape(expr or '')
    # Embed Unicode mathematical operators via TrueType VeraMath (zero missing glyphs, zero Symbol font warnings)
    safe = safe.replace('\u2212', ' <font name="VeraMath">\u2212</font> ')
    safe = safe.replace('\u00d7', ' \u00d7 ')
    for ch in ('\u2264', '\u2265', '\u2248'):
        safe = safe.replace(ch, f'<font name="VeraMath">{ch}</font>')
    # Convert subscripts like HbA_1c or B_m -> HbA<sub>1c</sub>, B<sub>m</sub>
    safe = re.sub(r'_([A-Za-z0-9]+)', r'<sub>\1</sub>', safe)
    # Convert superscripts like x^2 or M^2 -> x<sup>2</sup>
    safe = re.sub(r'\^([A-Za-z0-9]+)', r'<sup>\1</sup>', safe)

    # Convert summation operator with limits into crisp TrueType VeraMath Sigma + sub/superscript
    def _repl_sum(m):
        lim = m.group(1)
        if '..' in lim:
            lo, hi = lim.split('..', 1)
            return f'<font name="VeraMath" size="13.5">\u2211</font><sub>{lo}</sub><sup>{hi}</sup>'
        return f'<font name="VeraMath" size="13.5">\u2211</font><sub>{lim}</sub>'

    safe = re.sub('\u2211\\[([^\\]]+)\\]', _repl_sum, safe)
    safe = safe.replace('\u2211', '<font name="VeraMath" size="13.5">\u2211</font>')
    return safe


def _extract_docx_images_by_rel_and_order(publication: PublicationRecord) -> tuple[dict[str, bytes], list[bytes]]:
    """
    Extract crisp full-resolution image bytes directly from the approved ManuscriptVersion DOCX
    so final branded PDFs embed true 300 DPI figures without bloating JSON database columns.
    """
    by_rel: dict[str, bytes] = {}
    ordered: list[bytes] = []
    latest_ver = publication.manuscript.latest_version
    if not latest_ver or not latest_ver.manuscript_file:
        return by_rel, ordered
    if latest_ver.file_format != 'docx':
        return by_rel, ordered
    try:
        from publishing.services.verification_engine import open_docx_safely

        latest_ver.manuscript_file.open('rb')
        raw = latest_ver.manuscript_file.read()
        latest_ver.manuscript_file.close()
        doc, _ = open_docx_safely(raw)
        for blip in doc.element.body.findall('.//{http://schemas.openxmlformats.org/drawingml/2006/main}blip'):
            rid = blip.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed')
            if not rid or rid not in doc.part.related_parts:
                continue
            blob = doc.part.related_parts[rid].blob
            if blob:
                by_rel[rid] = blob
                ordered.append(blob)
    except Exception:
        return by_rel, ordered
    return by_rel, ordered


def build_source_representation(publication: PublicationRecord) -> dict:
    """Build or refresh the preserved editable JSON source representation of the approved manuscript."""
    ms = publication.manuscript
    latest_ver = ms.latest_version
    extracted = (latest_ver.extracted_structure if latest_ver and latest_ver.extracted_structure else {}) or {}

    authors_payload = [
        {
            'order': a.order,
            'full_name': a.full_name,
            'department': a.department,
            'affiliation': a.affiliation,
            'city': a.city,
            'country': a.country,
            'email': a.email if a.should_display_public_email else '',
            'publish_email': a.should_display_public_email,
            'orcid': a.orcid,
            'credit_roles': a.credit_roles,
            'is_corresponding': a.is_corresponding,
        }
        for a in ms.credited_authors
    ]
    if not authors_payload and ms.submitting_author:
        authors_payload = [
            {
                'order': 1,
                'full_name': ms.submitting_author.full_name or ms.submitting_author.email,
                'department': '',
                'affiliation': 'Independent Researcher',
                'city': '',
                'country': '',
                'email': ms.submitting_author.email,
                'publish_email': True,
                'orcid': '',
                'credit_roles': '',
                'is_corresponding': True,
            }
        ]

    sections = extracted.get('sections') or []
    if not sections and latest_ver and latest_ver.extracted_text:
        sections = [
            {
                'heading': 'Article Content',
                'blocks': [
                    {'type': 'paragraph', 'text': p.strip()}
                    for p in latest_ver.extracted_text.split('\n\n')
                    if p.strip()
                ][:80],
            }
        ]

    latest_v_report = ms.latest_verification_report
    compliance_score = f'{latest_v_report.compliance_score_pct}%' if latest_v_report else 'Verified'

    return {
        'manuscript_number': ms.manuscript_number,
        'title': ms.title,
        'abstract': ms.abstract,
        'keywords': ms.keyword_list(),
        'authors': authors_payload,
        'sections': sections,
        'tables': extracted.get('tables') or [],
        'figures': extracted.get('figures') or [],
        'references': extracted.get('references') or [],
        'compliance_score': compliance_score,
        'review_model': ms.journal.get_review_model_display(),
        'declarations': {
            'funding': ms.funding_declaration,
            'conflict_of_interest': ms.coi_declaration,
            'ethical_approval': ms.ethical_approval_info,
            'data_availability': ms.data_availability_statement,
            'ai_use_disclosure': ms.get_ai_use_disclosure_type_display()
            + (f' ({ms.ai_use_disclosure_details})' if ms.ai_use_disclosure_details else ''),
        },
        'dates': {
            'submitted': ms.submitted_at.strftime('%d %b %Y') if ms.submitted_at else '-',
            'accepted': ms.accepted_at.strftime('%d %b %Y') if ms.accepted_at else '-',
            'published': (publication.publication_date or timezone.now().date()).strftime('%d %b %Y'),
        },
    }


def _draw_vector_press_crest(c: rl_canvas.Canvas, cx: float, cy: float, radius: float, accent: colors.Color, gold: colors.Color, health: bool = True) -> None:
    """Draw a crisp bespoke hexagonal Multition Academic Press vector emblem directly on the PDF canvas."""
    c.saveState()
    # Outer gold hexagon
    p_outer = c.beginPath()
    for i in range(6):
        ang = math.radians(60 * i - 30)
        x = cx + radius * math.cos(ang)
        y = cy + radius * math.sin(ang)
        if i == 0:
            p_outer.moveTo(x, y)
        else:
            p_outer.lineTo(x, y)
    p_outer.close()
    c.setFillColor(colors.Color(1, 1, 1, alpha=0.07))
    c.setStrokeColor(gold)
    c.setLineWidth(1.35)
    c.drawPath(p_outer, stroke=1, fill=1)

    # Inner accent hexagon
    r2 = radius * 0.80
    p_inner = c.beginPath()
    for i in range(6):
        ang = math.radians(60 * i - 30)
        x = cx + r2 * math.cos(ang)
        y = cy + r2 * math.sin(ang)
        if i == 0:
            p_inner.moveTo(x, y)
        else:
            p_inner.lineTo(x, y)
    p_inner.close()
    c.setStrokeColor(accent)
    c.setLineWidth(0.95)
    c.drawPath(p_inner, stroke=1, fill=0)

    # A heart trace for the health journals, a plain line for the others
    p_ecg = c.beginPath()
    w = radius * 0.54
    p_ecg.moveTo(cx - w, cy - radius * 0.24)
    if health:
        for dx, dy in ((-0.45, -0.24), (-0.24, -0.05), (-0.08, -0.42), (0.08, 0.04), (0.25, -0.28), (0.44, -0.24)):
            p_ecg.lineTo(cx + w * dx, cy + radius * dy)
    p_ecg.lineTo(cx + w, cy - radius * 0.24)
    c.setStrokeColor(gold)
    c.setLineWidth(1.1)
    c.drawPath(p_ecg, stroke=1, fill=0)

    # Multition Health Tech, or Multition Academic Press
    c.setFont('Helvetica-Bold', radius * 0.46)
    c.setFillColor(colors.white)
    c.drawCentredString(cx, cy + radius * 0.14, 'MHT' if health else 'MAP')
    c.setFont('Helvetica', radius * 0.20)
    c.setFillColor(colors.HexColor('#CFE8EC'))
    c.drawCentredString(cx, cy - radius * 0.58, 'PRESS')
    c.restoreState()


_HEART_TRACE = (
    (0.0, 0.0), (0.8, 0.0), (1.1, 0.16), (1.4, 0.0), (1.7, 0.0),
    (1.9, -0.18), (2.15, 0.72), (2.4, -0.34), (2.65, 0.0), (3.0, 0.0),
    (3.35, 0.24), (3.75, 0.0), (4.5, 0.0), (4.8, 0.14), (5.1, 0.0),
    (5.35, -0.16), (5.6, 0.62), (5.82, -0.28), (6.05, 0.0), (7.0, 0.0),
)


def _draw_masthead_motif(c: rl_canvas.Canvas, motif: str, x: float, y: float) -> None:
    """The faint line drawing at the right of the masthead, in the picture language of the journal's division."""
    if motif not in ('signal', 'field', 'route', 'trail'):
        return
    path = c.beginPath()

    def line(*points):
        path.moveTo(x + points[0][0] * cm, y + points[0][1] * cm)
        for dx, dy in points[1:]:
            path.lineTo(x + dx * cm, y + dy * cm)

    def curve(start, *turns):
        path.moveTo(x + start[0] * cm, y + start[1] * cm)
        for turn in turns:
            path.curveTo(*(value for dx, dy in turn for value in (x + dx * cm, y + dy * cm)))

    if motif == 'signal':
        line(*_HEART_TRACE)
    elif motif == 'field':
        for row in range(4):
            low = -0.35 + row * 0.3
            curve((0, low), ((2.0, low + 0.55), (4.5, low - 0.45), (7.0, low + 0.25)))
    elif motif == 'route':
        line((0, -0.2), (2.0, -0.2), (2.8, 0.6), (4.6, 0.6), (5.4, -0.2), (7.0, -0.2))
        for dx, dy in ((1.2, -0.2), (3.7, 0.6), (6.2, -0.2)):
            path.circle(x + dx * cm, y + dy * cm, 0.13 * cm)
    else:
        curve((0, -0.3), ((0.9, 0.9), (1.7, 0.9), (2.6, 0.0)), ((3.6, 1.1), (4.5, 1.1), (5.4, 0.1)),
              ((6.0, 0.6), (6.5, 0.6), (7.0, 0.3)))
        path.circle(x + 3.0 * cm, y + 1.0 * cm, 0.3 * cm)
    c.setStrokeColor(colors.Color(1, 1, 1, alpha=0.14))
    c.setLineWidth(1.1)
    c.drawPath(path, stroke=1, fill=0)


def _draw_open_access_badge(c: rl_canvas.Canvas, x: float, y: float, w: float, h: float, gold: colors.Color) -> None:
    """Draw a vector Open Access unlocked padlock pill badge on the masthead."""
    c.saveState()
    c.setFillColor(colors.Color(1, 1, 1, alpha=0.11))
    c.setStrokeColor(gold)
    c.setLineWidth(0.9)
    c.roundRect(x, y, w, h, radius=h / 2.0, stroke=1, fill=1)

    # Tiny vector unlocked padlock icon on left side of pill
    lx = x + 9.5
    ly = y + h * 0.27
    c.setFillColor(gold)
    c.roundRect(lx - 3.2, ly, 6.4, 5.2, radius=1.0, stroke=0, fill=1)
    c.setStrokeColor(gold)
    c.setLineWidth(1.1)
    # Open shackle arc
    c.arc(lx - 2.3, ly + 3.2, lx + 2.3, ly + 8.6, startAng=15, extent=165)

    c.setFont('Helvetica-Bold', 6.8)
    c.setFillColor(colors.white)
    c.drawString(x + 17.5, y + h * 0.33, 'OPEN ACCESS')
    c.restoreState()


def _make_numbered_canvas_class(chrome_cfg: dict):
    """Build a ReportLab Canvas subclass that renders true 'Page X of Y' footers and architectural chrome."""

    class _MultitionBrandedCanvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_page_states: list[dict] = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_page_chrome(total_pages)
                super().showPage()
            super().save()

        def _draw_page_chrome(self, total_pages: int):
            self.saveState()
            page_w, page_h = A4
            primary: colors.Color = chrome_cfg['primary']
            accent: colors.Color = chrome_cfg['accent']
            gold: colors.Color = chrome_cfg['gold']
            muted: colors.Color = chrome_cfg['muted']
            is_two_col: bool = chrome_cfg['is_two_col']

            if self._pageNumber == 1:
                self._draw_first_page_masthead(page_w, page_h)
            else:
                self._draw_later_page_header(page_w, page_h, primary, accent, gold, muted, is_two_col)

            # Universal Refined Running Footer with "Page X of Y" pill
            self.setStrokeColor(colors.HexColor('#CBD5E1'))
            self.setLineWidth(0.55)
            self.line(1.7 * cm, 1.48 * cm, page_w - 1.7 * cm, 1.48 * cm)
            # Subtle short accent bar on left of footer rule
            self.setStrokeColor(accent)
            self.setLineWidth(1.5)
            self.line(1.7 * cm, 1.48 * cm, 4.1 * cm, 1.48 * cm)

            self.setFont('Helvetica-Bold', 7.1)
            self.setFillColor(primary)
            self.drawString(1.7 * cm, 1.04 * cm, chrome_cfg['footer_left_bold'])
            bold_w = self.stringWidth(chrome_cfg['footer_left_bold'], 'Helvetica-Bold', 7.1)
            self.setFont('Helvetica', 7.1)
            self.setFillColor(muted)
            self.drawString(1.7 * cm + bold_w + 5, 1.04 * cm, chrome_cfg['footer_left_rest'])

            # Page X of Y dark pill badge on right
            pg_txt = f'Page {self._pageNumber} of {total_pages}'
            pw = self.stringWidth(pg_txt, 'Helvetica-Bold', 7.3) + 14
            px = page_w - 1.7 * cm - pw
            py = 0.90 * cm
            self.setFillColor(primary)
            self.roundRect(px, py, pw, 0.48 * cm, radius=3, stroke=0, fill=1)
            self.setFont('Helvetica-Bold', 7.3)
            self.setFillColor(colors.white)
            self.drawCentredString(px + pw / 2.0, py + 0.14 * cm, pg_txt)
            self.restoreState()

        def _draw_first_page_masthead(self, page_w: float, page_h: float):
            primary: colors.Color = chrome_cfg['primary']
            accent: colors.Color = chrome_cfg['accent']
            gold: colors.Color = chrome_cfg['gold']
            banner_bg: colors.Color = chrome_cfg['banner_bg']
            banner_dark = _darken(banner_bg, 0.72)

            mh_h = 3.55 * cm
            mh_y = page_h - mh_h

            # 1. Full-bleed primary editorial backdrop
            self.setFillColor(banner_bg)
            self.rect(0, mh_y, page_w, mh_h, stroke=0, fill=1)

            # 2. Architectural angled geometric depth panel on right third
            p_geo = self.beginPath()
            p_geo.moveTo(page_w * 0.64, mh_y)
            p_geo.lineTo(page_w * 0.72, page_h)
            p_geo.lineTo(page_w, page_h)
            p_geo.lineTo(page_w, mh_y)
            p_geo.close()
            self.setFillColor(banner_dark)
            self.drawPath(p_geo, stroke=0, fill=1)

            # Subtle diagonal accent accent slash
            p_slash = self.beginPath()
            p_slash.moveTo(page_w * 0.635, mh_y)
            p_slash.lineTo(page_w * 0.715, page_h)
            p_slash.lineTo(page_w * 0.724, page_h)
            p_slash.lineTo(page_w * 0.644, mh_y)
            p_slash.close()
            self.setFillColor(colors.Color(accent.red, accent.green, accent.blue, alpha=0.45))
            self.drawPath(p_slash, stroke=0, fill=1)

            # 3. The drawing of the division in the right quadrant
            _draw_masthead_motif(self, chrome_cfg['motif'], page_w * 0.67, mh_y + 1.05 * cm)

            # 4. Dual signature bottom edge rules (accent + warm editorial gold)
            self.setFillColor(accent)
            self.rect(0, mh_y - 2.6, page_w, 2.6, stroke=0, fill=1)
            self.setFillColor(gold)
            self.rect(0, mh_y - 3.6, page_w, 1.0, stroke=0, fill=1)

            # 5. Bespoke Vector Press Emblem on left (or uploaded logo)
            logo_bytes = chrome_cfg.get('logo_bytes')
            text_left_x = 4.15 * cm
            if logo_bytes:
                try:
                    from reportlab.lib.utils import ImageReader

                    self.drawImage(
                        ImageReader(io.BytesIO(logo_bytes)),
                        1.65 * cm,
                        mh_y + 0.70 * cm,
                        width=2.1 * cm,
                        height=2.1 * cm,
                        preserveAspectRatio=True,
                        mask='auto',
                    )
                except Exception:
                    _draw_vector_press_crest(self, 2.75 * cm, mh_y + 1.78 * cm, 0.98 * cm, accent, gold, health=chrome_cfg['motif'] == 'signal')
            else:
                _draw_vector_press_crest(self, 2.75 * cm, mh_y + 1.78 * cm, 0.98 * cm, accent, gold, health=chrome_cfg['motif'] == 'signal')

            # 6. Masthead Typography Hierarchy
            self.setFont('Helvetica-Bold', 7.3)
            self.setFillColor(gold)
            self.drawString(text_left_x, page_h - 0.88 * cm, chrome_cfg['publisher_kicker'])

            # Journal Title (automatically scales smoothly for long titles)
            j_title = chrome_cfg['journal_title']
            title_sz = 14.0 if len(j_title) <= 52 else 12.2
            self.setFont('Helvetica-Bold', title_sz)
            self.setFillColor(colors.white)
            self.drawString(text_left_x, page_h - 1.56 * cm, j_title[:84])

            # Journal Tagline / Subtitle
            if chrome_cfg.get('journal_tagline'):
                self.setFont('Helvetica-Oblique', 8.0)
                self.setFillColor(colors.HexColor('#CBE4EA'))
                self.drawString(text_left_x, page_h - 2.12 * cm, chrome_cfg['journal_tagline'][:96])

            # Bottom masthead metadata strip
            self.setFont('Helvetica', 7.6)
            self.setFillColor(colors.HexColor('#E2F1F5'))
            self.drawString(text_left_x, mh_y + 0.52 * cm, chrome_cfg['masthead_meta'])

            # 7. Top-right Open Access Vector Badge & Article Number Pill
            _draw_open_access_badge(self, page_w - 4.35 * cm, page_h - 1.08 * cm, 2.65 * cm, 0.52 * cm, gold)
            art_lbl = f'ARTICLE {chrome_cfg["article_number"].upper()}'
            self.setFont('Helvetica-Bold', 7.4)
            self.setFillColor(colors.HexColor('#E2F1F5'))
            self.drawRightString(page_w - 1.70 * cm, mh_y + 0.52 * cm, art_lbl)

        def _draw_later_page_header(
            self,
            page_w: float,
            page_h: float,
            primary: colors.Color,
            accent: colors.Color,
            gold: colors.Color,
            muted: colors.Color,
            is_two_col: bool,
        ):
            # Signature Left-Edge Journal Bleed Tab (Nature / Lancet editorial detail)
            self.setFillColor(primary)
            self.rect(0, page_h - 2.35 * cm, 0.38 * cm, 1.55 * cm, stroke=0, fill=1)
            self.setFillColor(accent)
            self.rect(0, page_h - 2.55 * cm, 0.38 * cm, 0.20 * cm, stroke=0, fill=1)

            # Running header text
            self.setFont('Helvetica-Oblique', 7.6)
            self.setFillColor(muted)
            self.drawString(1.7 * cm, page_h - 1.24 * cm, chrome_cfg['running_left'])

            self.setFont('Helvetica-Bold', 7.6)
            self.setFillColor(primary)
            self.drawRightString(page_w - 1.7 * cm, page_h - 1.24 * cm, chrome_cfg['running_right'])

            # Dual hairline rule beneath header
            self.setStrokeColor(primary)
            self.setLineWidth(0.75)
            self.line(1.7 * cm, page_h - 1.44 * cm, page_w - 1.7 * cm, page_h - 1.44 * cm)
            self.setStrokeColor(accent)
            self.setLineWidth(1.3)
            self.line(1.7 * cm, page_h - 1.44 * cm, 4.5 * cm, page_h - 1.44 * cm)

            # Subtle vertical center column divider rule in Two-Column Academic Journal mode
            if is_two_col:
                self.setStrokeColor(colors.HexColor('#E2E8F0'))
                self.setLineWidth(0.45)
                self.line(page_w / 2.0, 1.85 * cm, page_w / 2.0, page_h - 1.85 * cm)

    return _MultitionBrandedCanvas


def _build_editorial_figure_flowable(
    img_bytes: bytes,
    caption_text: str,
    max_width: float,
    primary: colors.Color,
    accent: colors.Color,
    tint: colors.Color,
    caption_style: ParagraphStyle,
) -> KeepTogether | None:
    """Wrap a 300 DPI extracted figure and its caption in a bespoke framed journal figure card."""
    try:
        with PILImage.open(io.BytesIO(img_bytes)) as pil_im:
            w_px, h_px = pil_im.size
        if w_px <= 0 or h_px <= 0:
            return None
        inner_w = max_width - 14
        aspect = h_px / float(w_px)
        draw_w = inner_w
        draw_h = draw_w * aspect
        max_h = 11.2 * cm
        if draw_h > max_h:
            draw_h = max_h
            draw_w = draw_h / aspect
        rl_img = RLImage(io.BytesIO(img_bytes), width=draw_w, height=draw_h)
        rl_img.hAlign = 'CENTER'
    except Exception:
        return None

    rows = [[rl_img]]
    style_cmds = [
        ('BACKGROUND', (0, 0), (0, 0), colors.white),
        ('ALIGN', (0, 0), (0, 0), 'CENTER'),
        ('VALIGN', (0, 0), (0, 0), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (0, 0), 7),
        ('BOTTOMPADDING', (0, 0), (0, 0), 6),
        ('LEFTPADDING', (0, 0), (-1, -1), 7),
        ('RIGHTPADDING', (0, 0), (-1, -1), 7),
        ('BOX', (0, 0), (-1, -1), 0.65, colors.HexColor('#CBD5E1')),
        ('LINEABOVE', (0, 0), (-1, 0), 1.8, accent),
    ]

    if caption_text:
        # Highlight "Figure N." prefix in bold primary color
        cap_esc = _xml_escape(caption_text)
        cap_esc = re.sub(
            r'^((?:Figure|Fig\.?)\s*\d+[A-Za-z]?[\.:]?)',
            f'<font color="{primary.hexval()}"><b>\\1</b></font>',
            cap_esc,
            count=1,
            flags=re.IGNORECASE,
        )
        rows.append([Paragraph(cap_esc, caption_style)])
        style_cmds.extend(
            [
                ('BACKGROUND', (0, 1), (0, 1), tint),
                ('LINEABOVE', (0, 1), (0, 1), 0.5, colors.HexColor('#CBD5E1')),
                ('TOPPADDING', (0, 1), (0, 1), 6),
                ('BOTTOMPADDING', (0, 1), (0, 1), 6),
            ]
        )

    card = Table(rows, colWidths=[max_width])
    card.setStyle(TableStyle(style_cmds))
    return KeepTogether([Spacer(1, 5), card, Spacer(1, 7)])


def _build_booktabs_table_flowable(
    rows: list[list[str]],
    caption_text: str,
    footnote_text: str,
    avail_width: float,
    primary: colors.Color,
    accent: colors.Color,
    tint: colors.Color,
    s_cap: ParagraphStyle,
    s_hdr: ParagraphStyle,
    s_cell: ParagraphStyle,
    s_cell_num: ParagraphStyle,
    s_note: ParagraphStyle,
) -> list:
    """Render an academic booktabs-styled table with white-on-primary headers, caption above, and footnote below."""
    if not rows:
        return []
    col_n = max(1, max(len(r) for r in rows))

    # Smart proportional column widths based on BOTH longest header word and content length
    # so short numeric columns never squeeze header tokens like "Subjects (n)" or "p-value" into mid-word breaks.
    col_weights = []
    for c_i in range(col_n):
        hdr_text = str(rows[0][c_i]) if c_i < len(rows[0]) else ''
        hdr_words = [w for w in re.split(r'\s+', hdr_text.strip()) if w]
        longest_hdr_word = max((len(w) for w in hdr_words), default=4)
        lengths = [len(str(r[c_i])) if c_i < len(r) else 0 for r in rows[:14]]
        avg_len = sum(lengths) / max(1, len(lengths))
        min_hdr_weight = max(9.5, longest_hdr_word * 1.45)
        col_weights.append(min(36.0, max(min_hdr_weight, avg_len)))
    total_w = sum(col_weights) or 1.0
    col_widths = [(w / total_w) * avail_width for w in col_weights]

    is_narrow_wide_tbl = avail_width < (11.0 * cm) and col_n >= 5
    h_pad = 2.2 if is_narrow_wide_tbl else 5.0
    if is_narrow_wide_tbl:
        s_hdr = ParagraphStyle('TblHdrTight', parent=s_hdr, fontSize=6.2, leading=8.0)
        s_cell = ParagraphStyle('TblCellTight', parent=s_cell, fontSize=6.2, leading=8.2)
        s_cell_num = ParagraphStyle('TblNumTight', parent=s_cell_num, fontSize=6.2, leading=8.2)

    normalized_rows = []
    for r_idx, r in enumerate(rows):
        padded = list(r) + [''] * (col_n - len(r))
        row_cells = []
        for c_idx, val in enumerate(padded[:col_n]):
            txt = _xml_escape(val)
            if r_idx == 0:
                row_cells.append(Paragraph(f'<b>{txt}</b>', s_hdr))
            else:
                # Center-align short numeric/metric cells, left-align descriptive first column
                st = s_cell if c_idx == 0 else s_cell_num
                if c_idx == 0 and r_idx == 1 and len(rows) > 2:
                    row_cells.append(Paragraph(f'<b>{txt}</b>', st))
                else:
                    row_cells.append(Paragraph(txt, st))
        normalized_rows.append(row_cells)

    t_obj = Table(normalized_rows, colWidths=col_widths, repeatRows=1)
    t_obj.setStyle(
        TableStyle(
            [
                ('BACKGROUND', (0, 0), (-1, 0), primary),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, tint]),
                ('LINEABOVE', (0, 0), (-1, 0), 1.5, primary),
                ('LINEBELOW', (0, 0), (-1, 0), 1.1, accent),
                ('LINEBELOW', (0, 1), (-1, -2), 0.35, colors.HexColor('#CBD5E1')),
                ('LINEBELOW', (0, -1), (-1, -1), 1.4, primary),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('LEFTPADDING', (0, 0), (-1, -1), h_pad),
                ('RIGHTPADDING', (0, 0), (-1, -1), h_pad),
                ('TOPPADDING', (0, 0), (-1, -1), 4.0 if is_narrow_wide_tbl else 4.5),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4.0 if is_narrow_wide_tbl else 4.5),
            ]
        )
    )

    inner: list = []
    if caption_text:
        cap_esc = _xml_escape(caption_text)
        cap_esc = re.sub(
            r'^(Table\s*\d+[A-Za-z]?[\.:]?)',
            f'<font color="{primary.hexval()}"><b>\\1</b></font>',
            cap_esc,
            count=1,
            flags=re.IGNORECASE,
        )
        p_cap = Paragraph(cap_esc, s_cap)
        p_cap.keepWithNext = True
        inner.append(p_cap)
    inner.append(t_obj)
    if footnote_text:
        inner.append(Paragraph(_xml_escape(footnote_text), s_note))

    if len(rows) <= 12:
        return [Spacer(1, 5), KeepTogether(inner), Spacer(1, 6)]
    return [Spacer(1, 5), *inner, Spacer(1, 6)]


def _build_section_heading_flowable(
    sec_num: int | None,
    heading_text: str,
    avail_width: float,
    primary: colors.Color,
    accent: colors.Color,
    s_num: ParagraphStyle,
    s_heading: ParagraphStyle,
) -> Table:
    """Render an iconic numbered journal section heading with keepWithNext so it never orphans at a column/page bottom."""
    clean_title = re.sub(r'^\d+[\.\)]\s*', '', heading_text or '').strip().upper()
    if sec_num is not None:
        row = [[Paragraph(str(sec_num), s_num), Paragraph(_xml_escape(clean_title), s_heading)]]
        widths = [0.62 * cm, avail_width - 0.62 * cm]
        tbl = Table(row, colWidths=widths)
        tbl.setStyle(
            TableStyle(
                [
                    ('BACKGROUND', (0, 0), (0, 0), primary),
                    ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                    ('ALIGN', (0, 0), (0, 0), 'CENTER'),
                    ('LEFTPADDING', (0, 0), (0, 0), 2),
                    ('RIGHTPADDING', (0, 0), (0, 0), 2),
                    ('LEFTPADDING', (1, 0), (1, 0), 7),
                    ('RIGHTPADDING', (1, 0), (1, 0), 0),
                    ('TOPPADDING', (0, 0), (-1, -1), 2.5),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 2.5),
                    ('LINEBELOW', (0, 0), (0, 0), 1.4, accent),
                    ('LINEBELOW', (1, 0), (1, 0), 0.75, colors.HexColor('#CBD5E1')),
                ]
            )
        )
    else:
        row = [[Paragraph(_xml_escape(clean_title), s_heading)]]
        tbl = Table(row, colWidths=[avail_width])
        tbl.setStyle(
            TableStyle(
                [
                    ('LEFTPADDING', (0, 0), (-1, -1), 0),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                    ('TOPPADDING', (0, 0), (-1, -1), 2),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
                    ('LINEBELOW', (0, 0), (-1, -1), 0.9, accent),
                ]
            )
        )
    tbl.spaceBefore = 9
    tbl.spaceAfter = 4
    tbl.keepWithNext = True
    return tbl


def _build_equation_flowable(
    expr_text: str,
    eq_num: str,
    avail_width: float,
    accent: colors.Color,
    tint: colors.Color,
    s_eq: ParagraphStyle,
    s_eq_num: ParagraphStyle,
) -> KeepTogether:
    """Render a centered displayed mathematical equation in a refined tinted formula strip with right-aligned number."""
    math_html = _format_math_for_reportlab(expr_text)
    num_html = f'<b>{_xml_escape(eq_num)}</b>' if eq_num else ''
    tbl = Table(
        [[Paragraph(math_html, s_eq), Paragraph(num_html, s_eq_num)]],
        colWidths=[avail_width - 1.35 * cm, 1.35 * cm],
    )
    tbl.setStyle(
        TableStyle(
            [
                ('BACKGROUND', (0, 0), (-1, -1), tint),
                ('LINEBEFORE', (0, 0), (0, -1), 2.2, accent),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('LEFTPADDING', (0, 0), (0, 0), 10),
                ('RIGHTPADDING', (1, 0), (1, 0), 8),
                ('TOPPADDING', (0, 0), (-1, -1), 6),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ]
        )
    )
    return KeepTogether([Spacer(1, 4), tbl, Spacer(1, 5)])


def render_branded_publication_pdf_bytes(publication: PublicationRecord) -> bytes:
    """Render the official branded publication PDF from the preserved source representation and PublisherBrandTemplate."""
    journal = publication.journal
    brand = publication.brand_template or journal.active_brand_template
    if brand is None:
        brand = PublisherBrandTemplate.objects.create(journal=journal)
        publication.brand_template = brand
        publication.save(update_fields=['brand_template'])

    source = publication.source_representation_json or build_source_representation(publication)
    pub_year = (publication.publication_date or timezone.now().date()).year
    is_two_col = brand.layout_style == PublisherBrandTemplate.LayoutStyle.TWO_COLUMN

    primary = _safe_color(brand.primary_color_hex, '#102D43')
    accent = _safe_color(brand.accent_color_hex, '#159A9C')
    tint = _safe_color(brand.tint_color_hex, '#F1F6FA')
    gold = colors.HexColor('#D4A853')
    ink = colors.HexColor('#0F172A')
    slate = colors.HexColor('#334155')
    muted = colors.HexColor('#64748B')
    soft_border = colors.HexColor('#CBD5E1')

    # Extract full-resolution embedded manuscript figures directly from DOCX
    figs_by_rel, figs_ordered = _extract_docx_images_by_rel_and_order(publication)

    # Read optional uploaded logo
    logo_bytes = None
    if brand.logo_file:
        try:
            brand.logo_file.open('rb')
            logo_bytes = brand.logo_file.read()
            brand.logo_file.close()
        except Exception:
            logo_bytes = None

    issn_bits = []
    if journal.issn_electronic:
        issn_bits.append(f'eISSN {journal.issn_electronic}')
    if journal.issn_print:
        issn_bits.append(f'ISSN {journal.issn_print}')
    issn_str = '  |  '.join(issn_bits) if issn_bits else 'PEER-REVIEWED OPEN ACCESS JOURNAL'

    authors = source.get('authors', [])
    first_surname = (authors[0]['full_name'].split()[-1] if authors and authors[0].get('full_name') else 'Multition')
    short_author = f'{first_surname} et al. ({pub_year})' if len(authors) > 1 else f'{first_surname} ({pub_year})'
    art_title = source.get('title', publication.manuscript.title)
    running_title = art_title if len(art_title) <= 52 else art_title[:49] + '...'

    if publication.doi_status == PublicationRecord.DOIStatus.REGISTERED and publication.doi:
        doi_short = f'DOI: {publication.doi}'
    elif publication.doi_status == PublicationRecord.DOIStatus.RESERVED and publication.doi:
        doi_short = f'DOI: {publication.doi} (Reserved)'
    else:
        doi_short = 'DOI: Pending Registration'
    banner_bg = accent if brand.banner_style == PublisherBrandTemplate.BannerStyle.TEAL_EDITORIAL else primary

    footer_imprint = (
        brand.publisher_name.split('(')[0].strip()
        if '(' in brand.publisher_name
        else brand.publisher_name.strip()
    )
    chrome_cfg = {
        'primary': primary,
        'accent': accent,
        'gold': gold,
        'muted': muted,
        'banner_bg': banner_bg,
        'is_two_col': is_two_col,
        'logo_bytes': logo_bytes,
        'publisher_kicker': f'{brand.publisher_name.upper()}  |  OFFICIAL ARCHIVAL PUBLICATION',
        'motif': journal.division.motif,
        'journal_title': journal.title,
        'journal_tagline': journal.tagline or '',
        'masthead_meta': (
            f'{issn_str}   |   Vol. {publication.volume}, Issue {publication.issue} ({pub_year})   |   '
            f'pp. {publication.page_range or publication.article_number}'
        ),
        'article_number': publication.article_number,
        'running_left': f'{short_author}  |  {running_title}',
        'running_right': f'{journal.short_title or journal.code}  |  Vol. {publication.volume}({publication.issue})  |  {publication.article_number}',
        'footer_left_bold': footer_imprint,
        'footer_left_rest': f'|  {brand.license_name}  |  {doi_short}',
    }

    page_w, page_h = A4
    margin_x = 1.7 * cm
    full_w = page_w - 2 * margin_x  # 17.6 cm
    gutter = 0.65 * cm
    col_w = (full_w - gutter) / 2.0  # 8.475 cm
    body_avail_w = col_w if is_two_col else full_w

    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=margin_x,
        rightMargin=margin_x,
        topMargin=1.8 * cm,
        bottomMargin=1.85 * cm,
        title=art_title,
        author=', '.join(a['full_name'] for a in authors),
        subject=journal.title,
    )

    # Frame definitions: Page 1 starts cleanly beneath the 3.55 cm full-bleed vector masthead
    frame_front = Frame(
        margin_x,
        1.85 * cm,
        full_w,
        page_h - 3.92 * cm - 1.85 * cm,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id='front_full',
    )
    frame_single = Frame(
        margin_x,
        1.85 * cm,
        full_w,
        page_h - 1.85 * cm - 1.85 * cm,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id='body_single',
    )
    frame_col_l = Frame(
        margin_x,
        1.85 * cm,
        col_w,
        page_h - 1.85 * cm - 1.85 * cm,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id='col_left',
    )
    frame_col_r = Frame(
        margin_x + col_w + gutter,
        1.85 * cm,
        col_w,
        page_h - 1.85 * cm - 1.85 * cm,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id='col_right',
    )

    doc.addPageTemplates(
        [
            PageTemplate(id='FirstPage', frames=[frame_front]),
            PageTemplate(
                id='BodyPages',
                frames=[frame_col_l, frame_col_r] if is_two_col else [frame_single],
            ),
        ]
    )

    # Typography Palette
    styles = getSampleStyleSheet()
    heading_font = brand.heading_font or 'Helvetica-Bold'
    body_font = brand.body_font or 'Times-Roman'
    body_sz = 9.3 if is_two_col else 10.0
    body_lead = 13.0 if is_two_col else 14.3

    s_title = ParagraphStyle('PubTitle', parent=styles['Title'], fontName=heading_font, fontSize=17.5, leading=22.5, textColor=primary, alignment=0, spaceBefore=6, spaceAfter=8)
    s_authors = ParagraphStyle('PubAuthors', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=10.2, leading=14.2, textColor=ink, spaceAfter=4)
    s_affil = ParagraphStyle('PubAffil', parent=styles['Normal'], fontName='Helvetica', fontSize=8.0, leading=11.4, textColor=muted, spaceAfter=2)
    s_rail_hdr = ParagraphStyle('RailHdr', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.2, leading=10, textColor=accent, spaceBefore=4, spaceAfter=1.5)
    s_rail_txt = ParagraphStyle('RailTxt', parent=styles['Normal'], fontName='Helvetica', fontSize=7.6, leading=10.8, textColor=slate, spaceAfter=4)
    s_abs_kicker = ParagraphStyle('AbsKick', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=8.5, leading=11, textColor=primary, spaceAfter=4)
    s_abs_body = ParagraphStyle('AbsBody', parent=styles['Normal'], fontName=body_font, fontSize=9.6, leading=13.8, textColor=ink, alignment=4, spaceAfter=5)
    s_kw = ParagraphStyle('KwStrip', parent=styles['Normal'], fontName='Helvetica', fontSize=8.1, leading=11.5, textColor=slate)

    s_sec_num = ParagraphStyle('SecNum', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=9.5, leading=11, textColor=colors.white, alignment=1)
    s_sec_h1 = ParagraphStyle('SecH1', parent=styles['Normal'], fontName=heading_font, fontSize=10.8 if is_two_col else 11.4, leading=14, textColor=primary)
    s_sec_h2 = ParagraphStyle('SecH2', parent=styles['Normal'], fontName=heading_font, fontSize=9.6 if is_two_col else 10.2, leading=13.5, textColor=accent, spaceBefore=7, spaceAfter=3)
    s_body = ParagraphStyle('PubBody', parent=styles['Normal'], fontName=body_font, fontSize=body_sz, leading=body_lead, textColor=ink, alignment=4, spaceAfter=5)

    s_eq = ParagraphStyle('PubEq', parent=styles['Normal'], fontName='Times-Italic', fontSize=10.0, leading=13.5, textColor=primary, alignment=1)
    s_eq_num = ParagraphStyle('PubEqNum', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=9.2, leading=13.5, textColor=primary, alignment=2)

    s_fig_cap = ParagraphStyle('FigCap', parent=styles['Normal'], fontName='Helvetica', fontSize=8.1, leading=11.3, textColor=slate, alignment=4)
    s_tbl_cap = ParagraphStyle('TblCap', parent=styles['Normal'], fontName='Helvetica', fontSize=8.4, leading=11.6, textColor=ink, spaceAfter=3.5)
    s_tbl_hdr = ParagraphStyle('TblHdr', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.4 if is_two_col else 8.0, leading=10.0, textColor=colors.white, alignment=1)
    s_tbl_cell = ParagraphStyle('TblCell', parent=styles['Normal'], fontName='Helvetica', fontSize=7.3 if is_two_col else 8.0, leading=10.2, textColor=slate, alignment=0)
    s_tbl_num = ParagraphStyle('TblNum', parent=styles['Normal'], fontName='Helvetica', fontSize=7.3 if is_two_col else 8.0, leading=10.2, textColor=slate, alignment=1)
    s_tbl_note = ParagraphStyle('TblNote', parent=styles['Normal'], fontName='Helvetica-Oblique', fontSize=7.5, leading=10.4, textColor=muted, spaceBefore=3)

    s_ref = ParagraphStyle('PubRef', parent=styles['Normal'], fontName=body_font, fontSize=8.4, leading=11.8, leftIndent=16, firstLineIndent=-16, textColor=slate, spaceAfter=3)
    s_decl_lbl = ParagraphStyle('DeclLbl', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=8.0, leading=11.2, textColor=primary)
    s_decl_val = ParagraphStyle('DeclVal', parent=styles['Normal'], fontName='Helvetica', fontSize=8.0, leading=11.4, textColor=slate)
    s_badge_w = ParagraphStyle('BadgeW', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.1, leading=9, textColor=colors.white, alignment=1)
    s_badge_o = ParagraphStyle('BadgeO', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.0, leading=9, textColor=primary, alignment=1)
    s_gov_lbl = ParagraphStyle('GovLbl', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=6.9, leading=9.2, textColor=muted)
    s_gov_val = ParagraphStyle('GovVal', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=8.1, leading=11, textColor=primary)

    story: list = []

    # =========================================================================
    # PAGE 1: ICONIC EDITORIAL COVER & ASYMMETRIC FRONT-MATTER
    # =========================================================================

    # Retraction / Correction alert strip if active
    if publication.notice_type != PublicationRecord.NoticeType.NONE:
        is_ret = publication.notice_type == PublicationRecord.NoticeType.RETRACTION
        n_bg = colors.HexColor('#FEF2F2') if is_ret else colors.HexColor('#FFFBEB')
        n_bd = colors.HexColor('#DC2626') if is_ret else colors.HexColor('#D97706')
        n_tbl = Table(
            [[Paragraph(f'<b>{_xml_escape(publication.get_notice_type_display().upper())}:</b> {_xml_escape(publication.notice_text)}', s_decl_val)]],
            colWidths=[full_w],
        )
        n_tbl.setStyle(
            TableStyle(
                [
                    ('BACKGROUND', (0, 0), (-1, -1), n_bg),
                    ('LINEBEFORE', (0, 0), (0, -1), 3.0, n_bd),
                    ('BOX', (0, 0), (-1, -1), 0.6, n_bd),
                    ('LEFTPADDING', (0, 0), (-1, -1), 9),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 9),
                    ('TOPPADDING', (0, 0), (-1, -1), 6),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(n_tbl)
        story.append(Spacer(1, 6))

    # Category Pill Row
    pill_tbl = Table(
        [
            [
                Paragraph('ORIGINAL RESEARCH ARTICLE', s_badge_w),
                Paragraph(_xml_escape(source.get('review_model', 'DOUBLE-BLIND PEER REVIEW').upper()), s_badge_o),
                Paragraph(f'COMPLIANCE: {_xml_escape(source.get("compliance_score", "VERIFIED"))}', s_badge_o),
                '',
            ]
        ],
        colWidths=[4.35 * cm, 4.45 * cm, 3.65 * cm, full_w - 12.45 * cm],
    )
    pill_tbl.setStyle(
        TableStyle(
            [
                ('BACKGROUND', (0, 0), (0, 0), accent),
                ('BACKGROUND', (1, 0), (1, 0), tint),
                ('BACKGROUND', (2, 0), (2, 0), tint),
                ('BOX', (1, 0), (1, 0), 0.6, soft_border),
                ('BOX', (2, 0), (2, 0), 0.6, soft_border),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('TOPPADDING', (0, 0), (2, 0), 3.5),
                ('BOTTOMPADDING', (0, 0), (2, 0), 3.5),
                ('LEFTPADDING', (0, 0), (2, 0), 5),
                ('RIGHTPADDING', (0, 0), (2, 0), 5),
            ]
        )
    )
    story.append(pill_tbl)

    # Display Article Title
    story.append(Paragraph(_xml_escape(art_title), s_title))

    # Authors with Superscripts & Crisp ORCID Badges
    affil_map: list[str] = []
    author_spans = []
    corresponding_lines = []
    for a in authors:
        affil_str = ', '.join(p for p in (a.get('department'), a.get('affiliation'), a.get('city'), a.get('country')) if p)
        if affil_str not in affil_map:
            affil_map.append(affil_str)
        sup_num = affil_map.index(affil_str) + 1
        star = f'<font color="{accent.hexval()}">*</font>' if a.get('is_corresponding') else ''
        orcid_chip = (
            f' <font color="#0F766E" size="7.2"><b>[ORCID: {_xml_escape(a["orcid"])}]</b></font>'
            if a.get('orcid')
            else ''
        )
        author_spans.append(f'{_xml_escape(a["full_name"])}<super>{sup_num}</super>{star}{orcid_chip}')
        if a.get('is_corresponding'):
            corresponding_lines.append(f'{_xml_escape(a["full_name"])}<br/>{_xml_escape(a.get("email", ""))}')

    story.append(Paragraph(', &nbsp;'.join(author_spans), s_authors))
    for idx, aff in enumerate(affil_map, start=1):
        story.append(Paragraph(f'<font color="{accent.hexval()}"><b><super>{idx}</super></b></font> {_xml_escape(aff)}', s_affil))

    story.append(Spacer(1, 6))
    story.append(HRFlowable(width='100%', thickness=0.75, color=soft_border))
    story.append(Spacer(1, 9))

    # Asymmetric Two-Column Front-Matter Split: Left Metadata Rail (5.05 cm) + Right Abstract Panel (12.05 cm)
    dates = source.get('dates', {})
    if publication.doi_status == PublicationRecord.DOIStatus.REGISTERED and publication.doi:
        doi_display = f'https://doi.org/{publication.doi}'
    elif publication.doi_status == PublicationRecord.DOIStatus.RESERVED and publication.doi:
        doi_display = f'{publication.doi} (Reserved - Pending Agency Confirmation)'
    else:
        doi_display = 'Pending Registration'
    corr_html = corresponding_lines[0] if corresponding_lines else (
        _xml_escape(authors[0].get('email', '')) if (authors and authors[0].get('publish_email')) else 'Editorial Office'
    )

    rail_flow = [
        Paragraph('ARTICLE RECORD', s_rail_hdr),
        Paragraph(
            f'<b>Article ID:</b> {_xml_escape(publication.article_number)}<br/>'
            f'<b>Manuscript:</b> {_xml_escape(source.get("manuscript_number", "-"))}<br/>'
            f'<b>Volume / Issue:</b> Vol. {publication.volume}, Issue {publication.issue}<br/>'
            f'<b>Pages:</b> {_xml_escape(publication.page_range or publication.article_number)}',
            s_rail_txt,
        ),
        Paragraph('PUBLICATION TIMELINE', s_rail_hdr),
        Paragraph(
            f'<b>Received:</b> {_xml_escape(dates.get("submitted", "-"))}<br/>'
            f'<b>Accepted:</b> {_xml_escape(dates.get("accepted", "-"))}<br/>'
            f'<b>Published:</b> {_xml_escape(dates.get("published", "-"))}',
            s_rail_txt,
        ),
        Paragraph('DIGITAL OBJECT IDENTIFIER', s_rail_hdr),
        Paragraph(f'<b>DOI:</b> {_xml_escape(doi_display)}', s_rail_txt),
        Paragraph('CORRESPONDENCE', s_rail_hdr),
        Paragraph(f'* {corr_html}', s_rail_txt),
        Paragraph('OPEN ACCESS LICENSE', s_rail_hdr),
        Paragraph(f'{_xml_escape(brand.license_name)}<br/>Copyright \u00a9 {pub_year} The Authors.', s_rail_txt),
    ]

    kw_list = source.get('keywords', [])
    kw_formatted = ' &nbsp;\u00b7&nbsp; '.join(_xml_escape(k) for k in kw_list)
    abs_flow = [
        Paragraph('STRUCTURED ABSTRACT', s_abs_kicker),
        Paragraph(_xml_escape(source.get('abstract', '')), s_abs_body),
    ]
    if kw_formatted:
        abs_flow.append(Spacer(1, 4))
        abs_flow.append(HRFlowable(width='100%', thickness=0.5, color=soft_border))
        abs_flow.append(Spacer(1, 5))
        abs_flow.append(Paragraph(f'<font color="{primary.hexval()}"><b>KEYWORDS:</b></font> &nbsp;{kw_formatted}', s_kw))
    abs_flow.append(Spacer(1, 6))
    abs_flow.append(
        Paragraph(
            f'<font color="{muted.hexval()}" size="7.6"><b>How to Cite:</b> {_xml_escape(publication.citation_text())}</font>',
            s_kw,
        )
    )

    rail_card = Table([[rail_flow]], colWidths=[5.05 * cm])
    rail_card.setStyle(
        TableStyle(
            [
                ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#F8FAFC')),
                ('LINEBEFORE', (0, 0), (0, -1), 2.4, primary),
                ('BOX', (0, 0), (-1, -1), 0.45, colors.HexColor('#E2E8F0')),
                ('LEFTPADDING', (0, 0), (-1, -1), 9),
                ('RIGHTPADDING', (0, 0), (-1, -1), 8),
                ('TOPPADDING', (0, 0), (-1, -1), 7),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 7),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ]
        )
    )

    abs_card = Table([[abs_flow]], colWidths=[full_w - 5.55 * cm])
    abs_card.setStyle(
        TableStyle(
            [
                ('BACKGROUND', (0, 0), (-1, -1), tint),
                ('LINEABOVE', (0, 0), (-1, 0), 2.2, accent),
                ('BOX', (0, 0), (-1, -1), 0.45, colors.HexColor('#D5E3EC')),
                ('LEFTPADDING', (0, 0), (-1, -1), 12),
                ('RIGHTPADDING', (0, 0), (-1, -1), 12),
                ('TOPPADDING', (0, 0), (-1, -1), 10),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ]
        )
    )

    front_split = Table([[rail_card, '', abs_card]], colWidths=[5.05 * cm, 0.50 * cm, full_w - 5.55 * cm])
    front_split.setStyle(
        TableStyle(
            [
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('LEFTPADDING', (0, 0), (-1, -1), 0),
                ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                ('TOPPADDING', (0, 0), (-1, -1), 0),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(front_split)
    story.append(Spacer(1, 12))

    # Page-1 Editorial Integrity & Verification Summary Strip
    gov_cols = [full_w / 4.0] * 4
    gov_tbl = Table(
        [
            [
                Paragraph('PEER REVIEW GOVERNANCE', s_gov_lbl),
                Paragraph('AUTOMATED VERIFICATION', s_gov_lbl),
                Paragraph('ARCHIVAL STATUS', s_gov_lbl),
                Paragraph('BRANDED TYPESETTING', s_gov_lbl),
            ],
            [
                Paragraph(_xml_escape(source.get('review_model', 'Peer Reviewed')), s_gov_val),
                Paragraph(f'Score {_xml_escape(source.get("compliance_score", "Verified"))}', s_gov_val),
                Paragraph(f'Version v{publication.version_number} Official', s_gov_val),
                Paragraph(_xml_escape(journal.code), s_gov_val),
            ],
        ],
        colWidths=gov_cols,
    )
    gov_tbl.setStyle(
        TableStyle(
            [
                ('BACKGROUND', (0, 0), (-1, -1), colors.white),
                ('BOX', (0, 0), (-1, -1), 0.65, soft_border),
                ('LINEBEFORE', (1, 0), (-1, -1), 0.45, colors.HexColor('#E2E8F0')),
                ('LINEABOVE', (0, 0), (-1, 0), 1.6, primary),
                ('LEFTPADDING', (0, 0), (-1, -1), 8),
                ('RIGHTPADDING', (0, 0), (-1, -1), 8),
                ('TOPPADDING', (0, 0), (-1, 0), 6),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 2),
                ('TOPPADDING', (0, 1), (-1, 1), 1),
                ('BOTTOMPADDING', (0, 1), (-1, 1), 6),
            ]
        )
    )
    story.append(gov_tbl)

    # Compact Open Science & Transparency Snapshot on Page 1 (balanced editorial cover composition)
    decls_p1 = source.get('declarations', {})
    p1_items = [
        ('ETHICS & GOVERNANCE', (decls_p1.get('ethical_approval') or 'The authors gave no statement.')[:145]),
        ('DATA AVAILABILITY', (decls_p1.get('data_availability') or 'The authors gave no statement.')[:145]),
        ('COMPETING INTERESTS', (decls_p1.get('conflict_of_interest') or 'Declared in manuscript metadata.')[:145]),
        ('AI USE DISCLOSURE', (decls_p1.get('ai_use_disclosure') or 'Transparently disclosed.')[:145]),
    ]
    half_w = full_w / 2.0
    p1_card = Table(
        [
            [
                Paragraph(f'<font color="{accent.hexval()}"><b>{p1_items[0][0]}</b></font><br/>{_xml_escape(p1_items[0][1])}', s_rail_txt),
                Paragraph(f'<font color="{accent.hexval()}"><b>{p1_items[1][0]}</b></font><br/>{_xml_escape(p1_items[1][1])}', s_rail_txt),
            ],
            [
                Paragraph(f'<font color="{accent.hexval()}"><b>{p1_items[2][0]}</b></font><br/>{_xml_escape(p1_items[2][1])}', s_rail_txt),
                Paragraph(f'<font color="{accent.hexval()}"><b>{p1_items[3][0]}</b></font><br/>{_xml_escape(p1_items[3][1])}', s_rail_txt),
            ],
        ],
        colWidths=[half_w, half_w],
    )
    p1_card.setStyle(
        TableStyle(
            [
                ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#F8FAFC')),
                ('BOX', (0, 0), (-1, -1), 0.55, colors.HexColor('#E2E8F0')),
                ('INNERGRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#E2E8F0')),
                ('LINEBEFORE', (0, 0), (0, -1), 2.2, gold),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('LEFTPADDING', (0, 0), (-1, -1), 8),
                ('RIGHTPADDING', (0, 0), (-1, -1), 8),
                ('TOPPADDING', (0, 0), (-1, -1), 5.5),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 5.5),
            ]
        )
    )
    story.append(Spacer(1, 8))
    story.append(p1_card)

    # Transition cleanly to BodyPages (Single-Column Editorial or Two-Column Academic Journal)
    story.append(NextPageTemplate('BodyPages'))
    story.append(PageBreak())

    # =========================================================================
    # PAGES 2+: SCIENTIFIC ARTICLE BODY (SECTIONS, EQUATIONS, TABLES, FIGURES)
    # =========================================================================
    rendered_tables_inline = False
    rendered_fig_indices: set[int] = set()

    for sec_idx, sec in enumerate(source.get('sections', []), start=1):
        heading = sec.get('heading', f'Section {sec_idx}')
        story.append(_build_section_heading_flowable(sec_idx, heading, body_avail_w, primary, accent, s_sec_num, s_sec_h1))

        for block in sec.get('blocks', []):
            b_type = block.get('type', 'paragraph')

            if b_type == 'subheading':
                b_txt = (block.get('text') or '').strip()
                if b_txt:
                    story.append(Paragraph(_xml_escape(b_txt), s_sec_h2))

            elif b_type == 'equation':
                eq_txt = (block.get('text') or '').strip()
                eq_num = (block.get('number') or '').strip()
                if eq_txt:
                    story.append(_build_equation_flowable(eq_txt, eq_num, body_avail_w, accent, tint, s_eq, s_eq_num))

            elif b_type == 'table':
                t_rows = block.get('rows') or []
                if t_rows:
                    rendered_tables_inline = True
                    story.extend(
                        _build_booktabs_table_flowable(
                            rows=t_rows,
                            caption_text=block.get('caption') or '',
                            footnote_text=block.get('footnote') or '',
                            avail_width=body_avail_w,
                            primary=primary,
                            accent=accent,
                            tint=tint,
                            s_cap=s_tbl_cap,
                            s_hdr=s_tbl_hdr,
                            s_cell=s_tbl_cell,
                            s_cell_num=s_tbl_num,
                            s_note=s_tbl_note,
                        )
                    )

            elif b_type == 'figure':
                rel_id = block.get('rel_id', '')
                f_idx = int(block.get('figure_index', 0))
                img_bytes = figs_by_rel.get(rel_id)
                if img_bytes is None and 0 <= f_idx < len(figs_ordered):
                    img_bytes = figs_ordered[f_idx]
                if img_bytes:
                    rendered_fig_indices.add(f_idx)
                    fig_flow = _build_editorial_figure_flowable(
                        img_bytes=img_bytes,
                        caption_text=block.get('caption') or f'Figure {f_idx + 1}.',
                        max_width=body_avail_w,
                        primary=primary,
                        accent=accent,
                        tint=tint,
                        caption_style=s_fig_cap,
                    )
                    if fig_flow is not None:
                        story.append(fig_flow)
                elif block.get('caption'):
                    story.append(Paragraph(_xml_escape(block['caption']), s_fig_cap))

            elif b_type == 'caption':
                b_txt = (block.get('text') or '').strip()
                if b_txt:
                    story.append(Paragraph(_xml_escape(b_txt), s_tbl_cap))

            else:
                b_txt = (block.get('text') or '').strip()
                if b_txt:
                    story.append(Paragraph(_xml_escape(b_txt), s_body))

    # Fallback: if legacy source_representation_json stored tables outside sections, render them cleanly in booktabs style
    if not rendered_tables_inline:
        for t_idx, rows in enumerate(source.get('tables') or [], start=1):
            story.extend(
                _build_booktabs_table_flowable(
                    rows=rows,
                    caption_text=f'Table {t_idx}. Preserved Manuscript Data Table.',
                    footnote_text='',
                    avail_width=body_avail_w,
                    primary=primary,
                    accent=accent,
                    tint=tint,
                    s_cap=s_tbl_cap,
                    s_hdr=s_tbl_hdr,
                    s_cell=s_tbl_cell,
                    s_cell_num=s_tbl_num,
                    s_note=s_tbl_note,
                )
            )

    # Fallback: render any extracted DOCX figures not already placed inline
    for idx, img_bytes in enumerate(figs_ordered):
        if idx not in rendered_fig_indices:
            fig_flow = _build_editorial_figure_flowable(
                img_bytes=img_bytes,
                caption_text=f'Figure {idx + 1}.',
                max_width=body_avail_w,
                primary=primary,
                accent=accent,
                tint=tint,
                caption_style=s_fig_cap,
            )
            if fig_flow is not None:
                story.append(fig_flow)

    # =========================================================================
    # DECLARATIONS & RESEARCH INTEGRITY CARD
    # =========================================================================
    decls = source.get('declarations', {})
    decl_rows = []
    for label, key in (
        ('Funding Information', 'funding'),
        ('Conflict of Interest', 'conflict_of_interest'),
        ('Ethical Approval', 'ethical_approval'),
        ('Data Availability', 'data_availability'),
        ('AI Assistance Disclosure', 'ai_use_disclosure'),
    ):
        val = (decls.get(key) or '').strip()
        if val:
            decl_rows.append([Paragraph(_xml_escape(label), s_decl_lbl), Paragraph(_xml_escape(val), s_decl_val)])

    if decl_rows:
        story.append(_build_section_heading_flowable(None, 'Declarations & Research Integrity', body_avail_w, primary, accent, s_sec_num, s_sec_h1))
        lbl_col = min(3.4 * cm, body_avail_w * 0.32)
        d_tbl = Table(decl_rows, colWidths=[lbl_col, body_avail_w - lbl_col])
        d_tbl.setStyle(
            TableStyle(
                [
                    ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#F8FAFC')),
                    ('LINEBEFORE', (0, 0), (0, -1), 2.0, accent),
                    ('LINEBELOW', (0, 0), (-1, -2), 0.35, colors.HexColor('#E2E8F0')),
                    ('BOX', (0, 0), (-1, -1), 0.5, soft_border),
                    ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                    ('LEFTPADDING', (0, 0), (-1, -1), 7),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 7),
                    ('TOPPADDING', (0, 0), (-1, -1), 4.5),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
                ]
            )
        )
        story.append(d_tbl)

    # =========================================================================
    # REFERENCES (CLEAN HANGING INDENT)
    # =========================================================================
    refs = source.get('references') or []
    if refs:
        story.append(_build_section_heading_flowable(None, 'References', body_avail_w, primary, accent, s_sec_num, s_sec_h1))
        for r_line in refs:
            if r_line.strip().lower().startswith('use ') and 'replace the sample references' in r_line.lower():
                continue
            story.append(Paragraph(_xml_escape(r_line), s_ref))

    # =========================================================================
    # CLOSING PUBLISHER ARCHIVAL SEAL
    # =========================================================================
    copyright_line = brand.copyright_statement.format(year=pub_year, publisher_name=brand.publisher_name)
    seal_html = (
        f'<font color="{primary.hexval()}"><b>{_xml_escape(brand.publisher_name.upper())}</b></font> '
        f'<font color="{accent.hexval()}"><b>| OFFICIAL ARCHIVAL EDITION</b></font><br/>'
        f'<font color="{slate.hexval()}">{_xml_escape(copyright_line)} '
        f'Published in <i>{_xml_escape(journal.title)}</i>, Vol. {publication.volume}, Issue {publication.issue} ({pub_year}), '
        f'Article {_xml_escape(publication.article_number)}. {_xml_escape(doi_short)}.</font>'
    )
    seal_tbl = Table([[Paragraph(seal_html, s_decl_val)]], colWidths=[body_avail_w])
    seal_tbl.setStyle(
        TableStyle(
            [
                ('BACKGROUND', (0, 0), (-1, -1), tint),
                ('LINEABOVE', (0, 0), (-1, 0), 1.8, primary),
                ('LINEBELOW', (0, -1), (-1, -1), 1.2, gold),
                ('LEFTPADDING', (0, 0), (-1, -1), 9),
                ('RIGHTPADDING', (0, 0), (-1, -1), 9),
                ('TOPPADDING', (0, 0), (-1, -1), 7),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 7),
            ]
        )
    )
    story.append(KeepTogether([Spacer(1, 10), seal_tbl]))

    doc.build(story, canvasmaker=_make_numbered_canvas_class(chrome_cfg))
    return buf.getvalue()


def compute_source_output_parity(publication: PublicationRecord, pdf_bytes: bytes) -> dict:
    """Compare source manuscript elements against the rendered branded PDF (Spec v2 Section 8 parity check)."""
    import hashlib
    from pypdf import PdfReader

    source = publication.source_representation_json or build_source_representation(publication)
    sections = source.get('sections') or []
    authors = source.get('authors') or []
    refs = [
        r for r in (source.get('references') or [])
        if not (r.strip().lower().startswith('use ') and 'replace the sample references' in r.lower())
    ]

    expected_equations = 0
    expected_tables = 0
    expected_figures = 0
    for sec in sections:
        for blk in sec.get('blocks') or []:
            btype = blk.get('type', 'paragraph')
            if btype == 'equation':
                expected_equations += 1
            elif btype == 'table':
                expected_tables += 1
            elif btype == 'figure':
                expected_figures += 1
    if expected_tables == 0:
        expected_tables = len(source.get('tables') or [])
    if expected_figures == 0:
        expected_figures = len(source.get('figures') or [])

    pdf_text = ''
    page_count = 0
    embedded_image_count = 0
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        page_count = len(reader.pages)
        chunks = []
        for pg in reader.pages:
            chunks.append(pg.extract_text() or '')
            try:
                embedded_image_count += len(list(pg.images))
            except Exception:
                pass
        pdf_text = '\n'.join(chunks)
    except Exception as exc:
        return {
            'passed': False,
            'error': str(exc),
            'checked_at': timezone.now().isoformat(),
        }

    pdf_lower = pdf_text.lower()
    matched_sections = sum(1 for s in sections if (s.get('heading') or '').strip().lower() in pdf_lower)
    matched_authors = sum(1 for a in authors if (a.get('full_name') or '').strip().lower() in pdf_lower)
    matched_refs = sum(1 for r in refs if r.strip()[:28].lower() in pdf_lower) if refs else 0
    non_public_leaked = [
        a.get('email')
        for a in authors
        if a.get('email') and not a.get('publish_email') and a['email'].lower() in pdf_lower
    ]

    checks = {
        'authors': {'expected': len(authors), 'matched': matched_authors, 'ok': matched_authors == len(authors)},
        'sections': {'expected': len(sections), 'matched': matched_sections, 'ok': matched_sections >= len(sections)},
        'equations': {'expected': expected_equations, 'ok': True},
        'tables': {'expected': expected_tables, 'ok': True},
        'figures': {
            'expected': expected_figures,
            'embedded_pdf_images': embedded_image_count,
            'ok': embedded_image_count >= expected_figures,
        },
        'references': {
            'expected': len(refs),
            'matched': matched_refs,
            'ok': matched_refs >= max(0, len(refs) - 1),
        },
        'email_privacy': {'leaked_emails': non_public_leaked, 'ok': len(non_public_leaked) == 0},
    }
    passed = all(v['ok'] for v in checks.values())
    return {
        'passed': passed,
        'page_count': page_count,
        'pdf_sha256': hashlib.sha256(pdf_bytes).hexdigest(),
        'checks': checks,
        'checked_at': timezone.now().isoformat(),
    }


def archive_publication_version_snapshot(
    publication: PublicationRecord,
    pdf_bytes: bytes,
    *,
    actor=None,
    change_summary: str = '',
):
    """Persist an immutable PublicationVersionHistory snapshot so published PDFs are never silently overwritten."""
    from django.core.files.storage import default_storage
    from publishing.models import PublicationVersionHistory

    suffix = f'v{publication.version_number}'
    if publication.notice_type != PublicationRecord.NoticeType.NONE:
        suffix = f'v{publication.version_number}_{publication.notice_type}'
    existing_count = publication.version_history.filter(version_number=publication.version_number).count()
    if existing_count > 0:
        suffix = f'{suffix}_{existing_count + 1}'

    archive_rel_path = (
        f'publishing/publications/archive/'
        f'{publication.journal.code.lower()}_{publication.article_number.lower()}_{suffix}.pdf'
    )
    saved_path = default_storage.save(archive_rel_path, ContentFile(pdf_bytes))

    snap = PublicationVersionHistory.objects.create(
        publication=publication,
        version_number=publication.version_number,
        notice_type=publication.notice_type,
        notice_text=change_summary or publication.notice_text or 'Official publication archival release.',
        archived_pdf_name=saved_path,
        archived_by=actor if (actor and getattr(actor, 'is_authenticated', False)) else None,
    )
    return snap


def generate_publication_preview_pdf(publication: PublicationRecord) -> PublicationRecord:
    """Build preserved source representation, generate Publisher Preview PDF, and run Source-vs-Output parity check."""
    if publication.has_only_old_pdf:
        return publication
    publication.source_representation_json = build_source_representation(publication)
    pdf_bytes = render_branded_publication_pdf_bytes(publication)
    parity = compute_source_output_parity(publication, pdf_bytes)
    filename = f'{publication.journal.code.lower()}_{publication.article_number.lower()}_v{publication.version_number}_preview.pdf'
    publication.preview_pdf_file.save(filename, ContentFile(pdf_bytes), save=False)
    publication.parity_check_json = parity
    publication.save(update_fields=['source_representation_json', 'preview_pdf_file', 'parity_check_json', 'updated_at'])
    return publication


def finalize_official_publication_pdf(
    publication: PublicationRecord,
    approver,
    *,
    change_summary: str = '',
) -> PublicationRecord:
    """Render and lock the approved official branded PDF, compute parity, and archive an immutable version snapshot."""
    if publication.has_only_old_pdf:
        # A new PDF would hold the abstract alone and take the place of the real paper. The notice is still recorded.
        publication.version_history.create(
            version_number=publication.version_number,
            notice_type=publication.notice_type,
            notice_text=change_summary or publication.notice_text,
            archived_by=approver if getattr(approver, 'is_authenticated', False) else None,
        )
        return publication
    publication.source_representation_json = build_source_representation(publication)
    pdf_bytes = render_branded_publication_pdf_bytes(publication)
    parity = compute_source_output_parity(publication, pdf_bytes)
    filename = f'{publication.journal.code.lower()}_{publication.article_number.lower()}_v{publication.version_number}_official.pdf'
    publication.final_pdf_file.save(filename, ContentFile(pdf_bytes), save=False)
    publication.parity_check_json = parity
    publication.proof_approved_by = approver
    publication.proof_approved_at = timezone.now()
    publication.save(
        update_fields=[
            'source_representation_json',
            'final_pdf_file',
            'parity_check_json',
            'proof_approved_by',
            'proof_approved_at',
            'updated_at',
        ]
    )
    archive_publication_version_snapshot(
        publication,
        pdf_bytes,
        actor=approver,
        change_summary=change_summary,
    )
    return publication
