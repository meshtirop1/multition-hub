"""Official A4 Landscape Branded PDF Certificate (with QR Code & Dual Signatures) and Offer Letter PDF Generator."""

from __future__ import annotations

import hashlib
import io
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from multition.certificates.drawing import Look, Page, Signatory, draw_certificate


def _signature_of(user):
    profile = getattr(user, 'internship_profile', None) if user else None
    return profile.supervisor_signature_file if profile else None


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
    try:
        body = tpl.body_wording_template.format(
            recipient_name=escape(certificate.recipient_full_name),
            internship_title=escape(certificate.internship_or_project_title),
            department_name=escape(certificate.department_name),
            start_date=certificate.start_date.strftime('%d %B %Y'),
            completion_date=certificate.completion_date.strftime('%d %B %Y'),
            organization_name=escape(tpl.organization_name),
        )
    except (AttributeError, LookupError, ValueError) as error:
        raise ValidationError(
            f'The wording of the template "{tpl.name}" has a word in braces that we do not know. Correct the template first.'
        ) from error
    pdf_bytes = draw_certificate(Page(
        look=Look(
            organization_name=tpl.organization_name,
            organization_subtitle=tpl.organization_subtitle,
            primary=tpl.primary_color_hex,
            accent=tpl.accent_color_hex,
            gold=tpl.gold_color_hex,
            logo=tpl.logo_file,
        ),
        number=certificate.certificate_number,
        header=f'CERTIFICATE ID: {certificate.certificate_number}  |  VER. {certificate.version_number}',
        heading=certificate.get_certificate_type_display(),
        recipient=certificate.recipient_full_name,
        body=body,
        strip=(
            f'INTERNSHIP / PROJECT: {certificate.internship_or_project_title}   |   DEPARTMENT: {certificate.department_name}',
            f'Duration: {certificate.start_date:%d %b %Y} to {certificate.completion_date:%d %b %Y}   |   '
            f'Issued: {timezone.localdate():%d %B %Y}',
        ),
        signatories=(
            Signatory(
                certificate.supervisor_name, certificate.supervisor_title,
                image=_signature_of(certificate.enrollment.supervisor),
            ),
            Signatory(certificate.director_name, certificate.director_title, image=tpl.director_signature_file),
        ),
        verify_url=verification_absolute_url,
    ))
    return pdf_bytes, hashlib.sha256(pdf_bytes).hexdigest()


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
    # Names and titles are words that somebody typed, never markup.
    title, department = escape(app.opportunity.title), escape(offer.department.name)
    story = [
        Paragraph('MULTITION HEALTH TECH', sub),
        Paragraph('OFFICIAL INTERNSHIP OFFER LETTER', h1),
        Paragraph(f'Offer Reference: <b>{offer.offer_number}</b> &nbsp;|&nbsp; Date: {timezone.localdate():%d %B %Y} &nbsp;|&nbsp; Agreement Version: {escape(offer.agreement_version)}', body),
        Spacer(1, 0.3 * cm),
        Paragraph(f'Dear <b>{escape(app.full_legal_name)}</b>,', body),
        Paragraph(
            f'We are pleased to offer you an internship position as <b>{title}</b> '
            f'({app.opportunity.get_category_display()}) in the <b>{department}</b> department at Multition Health Tech.',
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
            story.append(Paragraph(escape(line.strip()), body))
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
    story.append(Paragraph(f'Sincerely,<br/><b>{escape(issuer)}</b><br/>Multition Health Tech Internship Program', body))

    doc.build(story)
    return buf.getvalue()
