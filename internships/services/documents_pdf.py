"""Official A4 Landscape Branded PDF Certificate (with QR Code & Dual Signatures) and Offer Letter PDF Generator."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import segno
from django.conf import settings
from django.core.files.base import ContentFile
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def _hex_color(value: str, fallback: str) -> colors.Color:
    try:
        return colors.HexColor(value or fallback)
    except Exception:
        return colors.HexColor(fallback)


def _draw_stylized_signature(c: canvas.Canvas, x_center: float, y_base: float, name: str, ink_color: colors.Color):
    """Draw a dignified calligraphic fallback signature flourish when no uploaded PNG signature is attached."""
    c.saveState()
    c.setFillColor(ink_color)
    c.setFont('Times-Italic', 16)
    c.drawCentredString(x_center, y_base + 0.35 * cm, name)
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


def _try_draw_image_file(c: canvas.Canvas, file_field, x: float, y: float, max_w: float, max_h: float) -> bool:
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


def build_certificate_pdf_bytes(certificate, verification_absolute_url: str) -> tuple[bytes, str]:
    """
    Generate an official A4 landscape branded certificate PDF with:
    - Organization branding, ornamental guilloche border, and badge
    - Recipient full name, internship/project title, department, dates
    - Dual authorized signatures (Supervisor + Organization Director)
    - Embedded QR code pointing to the public online verification URL
    - Unique Certificate ID and SHA-256 integrity hash
    """
    tpl = certificate.template
    primary = _hex_color(tpl.primary_color_hex, '#102D43')
    accent = _hex_color(tpl.accent_color_hex, '#159A9C')
    gold = _hex_color(tpl.gold_color_hex, '#B8933F')
    slate = colors.HexColor('#334155')
    muted = colors.HexColor('#64748B')
    cream = colors.HexColor('#FDFCF8')

    buf = io.BytesIO()
    width, height = landscape(A4)
    c = canvas.Canvas(buf, pagesize=(width, height))
    c.setTitle(f'{certificate.get_certificate_type_display()} - {certificate.recipient_full_name}')
    c.setAuthor(tpl.organization_name)
    c.setSubject(f'Certificate {certificate.certificate_number}')

    # Subtle archival parchment background
    c.setFillColor(cream)
    c.rect(0, 0, width, height, fill=1, stroke=0)

    # Top and bottom institutional accent bands
    c.setFillColor(primary)
    c.rect(0, height - 1.05 * cm, width, 1.05 * cm, fill=1, stroke=0)
    c.setFillColor(accent)
    c.rect(0, height - 1.22 * cm, width, 0.17 * cm, fill=1, stroke=0)
    c.setFillColor(primary)
    c.rect(0, 0, width, 0.55 * cm, fill=1, stroke=0)

    # Outer & inner certificate frames
    margin = 1.35 * cm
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

    # Header bar text
    c.setFillColor(colors.white)
    c.setFont('Helvetica-Bold', 10)
    c.drawString(margin, height - 0.72 * cm, tpl.organization_name.upper())
    c.setFont('Helvetica', 8.5)
    c.drawRightString(width - margin, height - 0.72 * cm, f'CERTIFICATE ID: {certificate.certificate_number}  |  VER. {certificate.version_number}')

    # Logo or institutional crest
    logo_drawn = _try_draw_image_file(c, tpl.logo_file, width / 2 - 2.0 * cm, height - 3.65 * cm, 4.0 * cm, 1.35 * cm)
    if not logo_drawn:
        c.setFillColor(primary)
        c.setFont('Helvetica-Bold', 14)
        c.drawCentredString(width / 2, height - 2.95 * cm, tpl.organization_name.upper())
        c.setFillColor(accent)
        c.setFont('Helvetica-Bold', 8.5)
        c.drawCentredString(width / 2, height - 3.42 * cm, tpl.organization_subtitle.upper())

    # Certificate Type Heading
    c.setFillColor(primary)
    c.setFont('Times-Bold', 28)
    c.drawCentredString(width / 2, height - 5.15 * cm, certificate.get_certificate_type_display().upper())

    # Ornamental rule
    c.setStrokeColor(gold)
    c.setLineWidth(1.4)
    c.line(width / 2 - 5.2 * cm, height - 5.55 * cm, width / 2 + 5.2 * cm, height - 5.55 * cm)

    # Lead-in & Recipient Full Name
    c.setFillColor(slate)
    c.setFont('Times-Italic', 13)
    c.drawCentredString(width / 2, height - 6.55 * cm, 'Proudly presented to')

    c.setFillColor(primary)
    c.setFont('Times-Bold', 26)
    c.drawCentredString(width / 2, height - 7.85 * cm, certificate.recipient_full_name)

    c.setStrokeColor(accent)
    c.setLineWidth(1.0)
    c.line(width / 2 - 6.8 * cm, height - 8.20 * cm, width / 2 + 6.8 * cm, height - 8.20 * cm)

    # Formatted citation wording
    body_text = tpl.body_wording_template.format(
        recipient_name=certificate.recipient_full_name,
        internship_title=certificate.internship_or_project_title,
        department_name=certificate.department_name,
        start_date=certificate.start_date.strftime('%d %B %Y'),
        completion_date=certificate.completion_date.strftime('%d %B %Y'),
        organization_name=tpl.organization_name,
    )
    body_style = ParagraphStyle(
        'CertBody',
        fontName='Times-Roman',
        fontSize=12.5,
        leading=18.5,
        alignment=1,
        textColor=slate,
    )
    para = Paragraph(body_text, body_style)
    pw = width - 7.2 * cm
    _, ph = para.wrap(pw, 5.0 * cm)
    para.drawOn(c, 3.6 * cm, height - 9.0 * cm - ph)

    # Program metadata strip
    meta_y = 6.25 * cm
    c.setFillColor(colors.HexColor('#F1F6FA'))
    c.setStrokeColor(colors.HexColor('#CBD5E1'))
    c.setLineWidth(0.6)
    c.roundRect(3.2 * cm, meta_y, width - 6.4 * cm, 1.3 * cm, 4, fill=1, stroke=1)
    c.setFillColor(primary)
    c.setFont('Helvetica-Bold', 8.5)
    c.drawCentredString(
        width / 2,
        meta_y + 0.78 * cm,
        f'INTERNSHIP / PROJECT: {certificate.internship_or_project_title}   |   DEPARTMENT: {certificate.department_name}',
    )
    c.setFillColor(slate)
    c.setFont('Helvetica', 8.5)
    c.drawCentredString(
        width / 2,
        meta_y + 0.30 * cm,
        f'Duration: {certificate.start_date:%d %b %Y} to {certificate.completion_date:%d %b %Y}   |   Issued: {timezone.localdate():%d %B %Y}',
    )

    # Dual Signatures (Left: Internship Supervisor, Right: Organization Director)
    sig_y = 3.25 * cm
    left_cx = 6.6 * cm
    right_cx = width - 9.8 * cm

    sup_profile = getattr(certificate.enrollment.supervisor, 'internship_profile', None) if certificate.enrollment.supervisor else None
    sup_sig_drawn = False
    if sup_profile and sup_profile.supervisor_signature_file:
        sup_sig_drawn = _try_draw_image_file(c, sup_profile.supervisor_signature_file, left_cx - 2.6 * cm, sig_y + 0.1 * cm, 5.2 * cm, 1.25 * cm)
    if not sup_sig_drawn:
        _draw_stylized_signature(c, left_cx, sig_y, certificate.supervisor_name, primary)

    c.setStrokeColor(primary)
    c.setLineWidth(0.9)
    c.line(left_cx - 3.1 * cm, sig_y, left_cx + 3.1 * cm, sig_y)
    c.setFillColor(primary)
    c.setFont('Helvetica-Bold', 9.5)
    c.drawCentredString(left_cx, sig_y - 0.45 * cm, certificate.supervisor_name)
    c.setFillColor(muted)
    c.setFont('Helvetica', 8.5)
    c.drawCentredString(left_cx, sig_y - 0.85 * cm, certificate.supervisor_title)

    dir_sig_drawn = _try_draw_image_file(c, tpl.director_signature_file, right_cx - 2.6 * cm, sig_y + 0.1 * cm, 5.2 * cm, 1.25 * cm)
    if not dir_sig_drawn:
        _draw_stylized_signature(c, right_cx, sig_y, certificate.director_name, primary)

    c.setStrokeColor(primary)
    c.setLineWidth(0.9)
    c.line(right_cx - 3.1 * cm, sig_y, right_cx + 3.1 * cm, sig_y)
    c.setFillColor(primary)
    c.setFont('Helvetica-Bold', 9.5)
    c.drawCentredString(right_cx, sig_y - 0.45 * cm, certificate.director_name)
    c.setFillColor(muted)
    c.setFont('Helvetica', 8.5)
    c.drawCentredString(right_cx, sig_y - 0.85 * cm, certificate.director_title)

    # QR Code Verification Box (Bottom Right)
    qr = segno.make(verification_absolute_url, error='m')
    qr_buf = io.BytesIO()
    qr.save(qr_buf, kind='png', scale=4, border=1, dark='#102D43', light='#FFFFFF')
    qr_buf.seek(0)
    qr_img = ImageReader(qr_buf)
    qr_size = 2.65 * cm
    qr_x = width - margin - qr_size - 0.65 * cm
    qr_y = 2.15 * cm
    c.setFillColor(colors.white)
    c.setStrokeColor(accent)
    c.setLineWidth(0.8)
    c.rect(qr_x - 0.15 * cm, qr_y - 0.15 * cm, qr_size + 0.30 * cm, qr_size + 0.30 * cm, fill=1, stroke=1)
    c.drawImage(qr_img, qr_x, qr_y, width=qr_size, height=qr_size)
    c.setFillColor(primary)
    c.setFont('Helvetica-Bold', 7)
    c.drawCentredString(qr_x + qr_size / 2, qr_y - 0.45 * cm, 'SCAN TO VERIFY')

    # Bottom verification URL line
    c.setFillColor(muted)
    c.setFont('Helvetica', 7.5)
    c.drawString(margin + 0.55 * cm, 1.45 * cm, f'Online Verification: {verification_absolute_url}')
    c.setFillColor(colors.white)
    c.setFont('Helvetica', 7.5)
    c.drawCentredString(width / 2, 0.20 * cm, f'Issued by {tpl.organization_name}  |  Authentic Credential ID {certificate.certificate_number}')

    c.showPage()
    c.save()
    pdf_bytes = buf.getvalue()
    sha256_hex = hashlib.sha256(pdf_bytes).hexdigest()
    return pdf_bytes, sha256_hex


def build_offer_letter_pdf_bytes(offer) -> bytes:
    """Generate a formal branded A4 PDF internship offer letter."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=2.2 * cm,
        rightMargin=2.2 * cm,
        topMargin=2.0 * cm,
        bottomMargin=2.0 * cm,
        title=f'Internship Offer Letter - {offer.offer_number}',
    )
    styles = getSampleStyleSheet()
    navy = colors.HexColor('#102D43')
    teal = colors.HexColor('#159A9C')

    h1 = ParagraphStyle('OfferH1', parent=styles['Heading1'], fontName='Helvetica-Bold', fontSize=18, textColor=navy, spaceAfter=4)
    sub = ParagraphStyle('OfferSub', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=9.5, textColor=teal, spaceAfter=14)
    body = ParagraphStyle('OfferBody', parent=styles['Normal'], fontName='Times-Roman', fontSize=11, leading=16, spaceAfter=8)
    bold_body = ParagraphStyle('OfferBold', parent=body, fontName='Helvetica-Bold', fontSize=10, textColor=navy)

    app = offer.application
    story = [
        Paragraph('MULTITION HEALTH TECH', sub),
        Paragraph('OFFICIAL INTERNSHIP OFFER LETTER', h1),
        Paragraph(f'Offer Reference: <b>{offer.offer_number}</b> &nbsp;|&nbsp; Date: {timezone.localdate():%d %B %Y} &nbsp;|&nbsp; Agreement Version: {offer.agreement_version}', body),
        Spacer(1, 0.3 * cm),
        Paragraph(f'Dear <b>{app.full_legal_name}</b>,', body),
        Paragraph(
            f'We are pleased to offer you an internship position as <b>{app.opportunity.title}</b> '
            f'({app.opportunity.get_category_display()}) in the <b>{offer.department.name}</b> department at Multition Health Tech.',
            body,
        ),
        Spacer(1, 0.25 * cm),
    ]

    summary_rows = [
        ['Internship Title', app.opportunity.title],
        ['Department', offer.department.name],
        ['Assigned Supervisor', (offer.supervisor.full_name or offer.supervisor.email) if offer.supervisor else 'To be assigned prior to start'],
        ['Work Arrangement', offer.get_work_arrangement_display()],
        ['Start Date', offer.start_date.strftime('%d %B %Y') if offer.start_date else 'Upon onboarding completion'],
        ['Expected End Date', offer.end_date.strftime('%d %B %Y') if offer.end_date else 'Deliverable-based completion'],
        ['Compensation / Stipend', offer.compensation_summary or app.opportunity.compensation_details or app.opportunity.get_compensation_type_display()],
        ['Acceptance Deadline', offer.acceptance_deadline.strftime('%d %B %Y')],
    ]
    tbl = Table(summary_rows, colWidths=[5.2 * cm, 11.4 * cm])
    tbl.setStyle(
        TableStyle([
            ('BACKGROUND', (0, 0), (0, -1), colors.HexColor('#F1F6FA')),
            ('TEXTCOLOR', (0, 0), (0, -1), navy),
            ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
            ('FONTNAME', (1, 0), (1, -1), 'Times-Roman'),
            ('FONTSIZE', (0, 0), (-1, -1), 10),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
            ('PADDING', (0, 0), (-1, -1), 6),
        ])
    )
    story.append(tbl)
    story.append(Spacer(1, 0.45 * cm))
    story.append(Paragraph('Terms, Conditions & Confidentiality', bold_body))
    for line in (offer.terms_and_conditions or '').splitlines():
        if line.strip():
            story.append(Paragraph(line.strip(), body))
    story.append(Spacer(1, 0.5 * cm))
    story.append(
        Paragraph(
            f'Please sign in to your Multition Internship Portal before <b>{offer.acceptance_deadline:%d %B %Y}</b> '
            'to formally accept or decline this offer and proceed to onboarding.',
            body,
        )
    )
    story.append(Spacer(1, 0.6 * cm))
    issuer = (offer.issued_by.full_name or offer.issued_by.email) if offer.issued_by else 'Internship Recruitment Office'
    story.append(Paragraph(f'Sincerely,<br/><b>{issuer}</b><br/>Multition Health Tech Internship Program', body))

    doc.build(story)
    return buf.getvalue()
