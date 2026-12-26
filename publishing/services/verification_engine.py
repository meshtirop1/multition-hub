"""
Stage 1 Automated Manuscript Template Verification Engine.

Inspects uploaded Microsoft Word (.docx) and PDF (.pdf) manuscripts against the
admin-configured TemplateFormattingRule of the selected journal's active template.
Calculates a transparent formatting compliance score (never treated as scientific quality),
extracts preserved structured content for final publishing, and generates downloadable
PDF verification reports.
"""

from __future__ import annotations

import io
import re
import zipfile
import zlib
from collections import Counter
from copy import deepcopy
from decimal import Decimal
from typing import Any
from xml.sax.saxutils import escape

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from PIL import Image
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from publishing.models import (
    JournalAuthorTemplate,
    ManuscriptVersion,
    TemplateFormattingRule,
    VerificationReport,
)

EMU_PER_CM = 360000.0
EMU_PER_INCH = 914400.0
POINTS_PER_CM = 28.3464567

EMAIL_RE = re.compile(r'(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')
FOOTNOTE_RE = re.compile(r'<w:footnote\s[^<>]*w:id="[1-9]\d*"')
IEEE_REF_RE = re.compile(r'^\s*\[\d+\]\s+.+')
VANCOUVER_REF_RE = re.compile(r'^\s*\d+\.\s+.+')
YEAR_RE = re.compile(r'\b(19|20)\d{2}\b')
IEEE_IN_TEXT_RE = re.compile(r'\[\d+(?:\s*[-,]\s*\d+)*\]')
AUTHOR_YEAR_IN_TEXT_RE = re.compile(r'\([A-Z][A-Za-z\-]+(?:\s+(?:et al\.|&|and)\s+[A-Z][A-Za-z\-]+)?,\s*(?:19|20)\d{2}[a-z]?\)')
FIGURE_CAPTION_RE = re.compile(r'^\s*(?:Figure|Fig\.)\s*\d+[\.\:\-\s]+.+', re.IGNORECASE)
TABLE_CAPTION_RE = re.compile(r'^\s*Table\s*\d+[\.\:\-\s]+.+', re.IGNORECASE)


def _check_item(
    category: str,
    check_name: str,
    status: str,
    expected: str,
    actual: str,
    message: str,
    recommendation: str = '',
    *,
    severity: str = 'blocking',
    weight: float = 1.0,
    location: str = '',
) -> dict[str, Any]:
    return {
        'category': category,
        'check_name': check_name,
        'status': status,  # 'pass' | 'warning' | 'fail' | 'not_verifiable'
        'severity': severity,  # 'blocking' | 'warning' | 'info'
        'weight': weight,
        'location': location,
        'expected': expected,
        'actual': actual,
        'message': message,
        'recommendation': recommendation,
    }


def _emu_to_cm(emu: int | None) -> float:
    if not emu:
        return 0.0
    return round(float(emu) / EMU_PER_CM, 2)


def _effective_run_font_name(run, paragraph, doc) -> str | None:
    if run.font and run.font.name:
        return run.font.name
    if paragraph.style and paragraph.style.font and paragraph.style.font.name:
        return paragraph.style.font.name
    normal = doc.styles['Normal'] if 'Normal' in doc.styles else None
    if normal and normal.font and normal.font.name:
        return normal.font.name
    return None


def _effective_run_font_size(run, paragraph, doc) -> float | None:
    if run.font and run.font.size:
        return round(run.font.size.pt, 1)
    if paragraph.style and paragraph.style.font and paragraph.style.font.size:
        return round(paragraph.style.font.size.pt, 1)
    normal = doc.styles['Normal'] if 'Normal' in doc.styles else None
    if normal and normal.font and normal.font.size:
        return round(normal.font.size.pt, 1)
    return None


def _effective_line_spacing(paragraph, doc) -> float | None:
    ls = paragraph.paragraph_format.line_spacing
    if ls is not None:
        if isinstance(ls, (int, float)):
            return round(float(ls), 2)
        if hasattr(ls, 'pt'):
            return round(ls.pt / 12.0, 2)
    if paragraph.style and paragraph.style.paragraph_format.line_spacing is not None:
        sls = paragraph.style.paragraph_format.line_spacing
        if isinstance(sls, (int, float)):
            return round(float(sls), 2)
    normal = doc.styles['Normal'] if 'Normal' in doc.styles else None
    if normal and normal.paragraph_format.line_spacing is not None:
        nls = normal.paragraph_format.line_spacing
        if isinstance(nls, (int, float)):
            return round(float(nls), 2)
    return None


def _has_docx_page_numbers(doc: Document) -> bool:
    for sec in doc.sections:
        for container in (sec.footer, sec.header, sec.first_page_footer, sec.first_page_header):
            if not container:
                continue
            xml_str = container._element.xml
            if 'PAGE' in xml_str or 'w:pgNum' in xml_str:
                return True
    return False


def _detect_docx_columns(section) -> int:
    cols = section._sectPr.find(qn('w:cols'))
    if cols is not None:
        num = cols.get(qn('w:num'))
        if num and num.isdigit():
            return int(num)
    return 1


def _normalize_heading_label(text: str) -> str:
    # The number in front, such as "2.", "2.1" or "IV.". Not the first letter of "Introduction".
    cleaned = re.sub(r'^(?:\d+(?:\.\d+)*[.)]?\s*|[IVXLC]+(?:[.)]\s*|\s+))', '', text.strip())
    return cleaned.strip(' :.-').lower()


def _extract_docx_images_info(doc: Document) -> list[dict[str, Any]]:
    images_info: list[dict[str, Any]] = []
    for idx, shape in enumerate(doc.inline_shapes, start=1):
        width_in = float(shape.width) / EMU_PER_INCH if shape.width else 0.0
        height_in = float(shape.height) / EMU_PER_INCH if shape.height else 0.0
        info: dict[str, Any] = {
            'index': idx,
            'display_width_cm': _emu_to_cm(shape.width),
            'display_height_cm': _emu_to_cm(shape.height),
            'pixel_width': None,
            'pixel_height': None,
            'effective_dpi': None,
        }
        try:
            blip_elems = shape._inline.xpath('.//*[local-name()="blip"]')
            if blip_elems:
                r_id = blip_elems[0].get(qn('r:embed'))
                if r_id and r_id in doc.part.related_parts:
                    img_blob = doc.part.related_parts[r_id].blob
                    with Image.open(io.BytesIO(img_blob)) as pil_img:
                        px_w, px_h = pil_img.size
                        info['pixel_width'] = px_w
                        info['pixel_height'] = px_h
                        if width_in > 0.1:
                            info['effective_dpi'] = round(px_w / width_in)
                        elif pil_img.info.get('dpi'):
                            dpi_tuple = pil_img.info['dpi']
                            info['effective_dpi'] = round(float(dpi_tuple[0]))
        except Exception:
            pass
        images_info.append(info)
    return images_info


def _check_sections_and_references(
    paragraphs_text: list[str],
    headings_found: list[str],
    rules: TemplateFormattingRule,
    manuscript,
    checks: list[dict[str, str]],
) -> dict[str, Any]:
    """Shared structural verification for required sections, author metadata, abstract/keywords, and references."""
    normalized_headings = {_normalize_heading_label(h) for h in headings_found if h.strip()}
    # Also scan short standalone lines that act as headings
    for p_txt in paragraphs_text:
        s = p_txt.strip()
        if 2 <= len(s) <= 65 and len(s.split()) <= 6:
            normalized_headings.add(_normalize_heading_label(s))

    # Required sections check
    required_sections = list(rules.required_sections or [])
    missing_sections = []
    matched_sections = []
    for req in required_sections:
        req_norm = _normalize_heading_label(req)
        aliases = {req_norm}
        if req_norm == 'methodology':
            aliases.update({'methods', 'materials and methods', 'method', 'experimental methodology'})
        elif req_norm == 'conclusion':
            aliases.update({'conclusions', 'conclusion and future work'})
        elif req_norm == 'related work':
            aliases.update({'literature review', 'background'})
        elif req_norm == 'ethical approval':
            aliases.update({'ethics', 'ethics statement', 'ethical considerations'})

        if any(a in normalized_headings or any(a in h for h in normalized_headings) for a in aliases):
            matched_sections.append(req)
        else:
            missing_sections.append(req)

    if not missing_sections:
        checks.append(
            _check_item(
                'Structure',
                'Required Manuscript Sections',
                'pass',
                ', '.join(required_sections),
                f'All {len(required_sections)} required sections detected',
                'All mandatory sections configured for this journal template are present.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Structure',
                'Required Manuscript Sections',
                'fail',
                ', '.join(required_sections),
                f'Missing: {", ".join(missing_sections)}',
                f'The manuscript is missing {len(missing_sections)} required section heading(s).',
                f'Add clearly labeled heading(s) for: {", ".join(missing_sections)}.',
            )
        )

    # Abstract word count check (check submitted metadata or document abstract block)
    abstract_text = (manuscript.abstract or '').strip()
    abs_words = len(abstract_text.split())
    if rules.min_abstract_words <= abs_words <= rules.max_abstract_words:
        checks.append(
            _check_item(
                'Structure',
                'Abstract Length',
                'pass',
                f'{rules.min_abstract_words} to {rules.max_abstract_words} words',
                f'{abs_words} words',
                'Abstract word count falls within the configured journal window.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Structure',
                'Abstract Length',
                'warning' if abs_words >= 40 else 'fail',
                f'{rules.min_abstract_words} to {rules.max_abstract_words} words',
                f'{abs_words} words',
                'Abstract word count is outside the journal guidelines.',
                f'Revise the abstract to between {rules.min_abstract_words} and {rules.max_abstract_words} words.',
            )
        )

    # Keywords check
    kw_list = manuscript.keyword_list()
    if len(kw_list) >= rules.min_keywords_count:
        checks.append(
            _check_item(
                'Structure',
                'Keywords Completeness',
                'pass',
                f'>= {rules.min_keywords_count} keywords',
                f'{len(kw_list)} keywords provided',
                'Manuscript keywords satisfy the minimum indexing requirement.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Structure',
                'Keywords Completeness',
                'fail',
                f'>= {rules.min_keywords_count} keywords',
                f'{len(kw_list)} keywords',
                'Insufficient academic keywords provided for repository indexing.',
                f'Provide at least {rules.min_keywords_count} comma-separated keywords.',
            )
        )

    # Author Information Structure check (both structured DB authors and document header lines)
    authors = list(manuscript.authors.all())
    author_issues = []
    if not authors:
        author_issues.append('No structured author records provided')
    else:
        if rules.require_author_full_name and any(not a.full_name.strip() for a in authors):
            author_issues.append('One or more authors missing full name')
        if rules.require_author_affiliation and any(not a.affiliation.strip() for a in authors):
            author_issues.append('One or more authors missing institutional affiliation')
        if rules.require_author_city_country and any(not (a.city.strip() and a.country.strip()) for a in authors):
            author_issues.append('One or more authors missing city or country')
        if rules.require_author_email and any(not EMAIL_RE.match(a.email.strip()) for a in authors):
            author_issues.append('One or more authors missing a valid email address')
        if rules.require_corresponding_author and not any(a.is_corresponding for a in authors):
            author_issues.append('No corresponding author designated')

    doc_top_text = '\n'.join(paragraphs_text[:12])
    doc_has_email = bool(EMAIL_RE.search(doc_top_text))
    if not author_issues and doc_has_email:
        checks.append(
            _check_item(
                'Authorship',
                'Standardized Author & Affiliation Block',
                'pass',
                'Full name, affiliation, city, country, email, corresponding author',
                f'{len(authors)} author(s) verified in metadata and manuscript header',
                'Author metadata and document header conform to the standardized author structure.',
            )
        )
    elif not author_issues and not doc_has_email:
        checks.append(
            _check_item(
                'Authorship',
                'Standardized Author & Affiliation Block',
                'warning',
                'Author block with email in document header',
                f'{len(authors)} author(s) in portal metadata; email not detected in first 12 lines of file',
                'Portal metadata is complete, but an author email was not detected near the top of the uploaded document.',
                'Ensure the manuscript header includes full name, department, institution, city, country, and email (unless preparing a double-blind anonymized copy).',
            )
        )
    else:
        checks.append(
            _check_item(
                'Authorship',
                'Standardized Author & Affiliation Block',
                'fail',
                'Full name, affiliation, city, country, email, corresponding author',
                '; '.join(author_issues),
                'Author information is incomplete against the journal author structure.',
                'Complete every author name, institutional affiliation, city, country, email, and corresponding-author designation.',
            )
        )

    # References section extraction & citation style inspection
    ref_start_idx = None
    for idx, line in enumerate(paragraphs_text):
        if _normalize_heading_label(line) in {'references', 'bibliography', 'works cited'}:
            ref_start_idx = idx
            break

    ref_entries: list[str] = []
    if ref_start_idx is not None:
        for line in paragraphs_text[ref_start_idx + 1 :]:
            s = line.strip()
            if not s:
                continue
            if len(s) <= 45 and _normalize_heading_label(s) in {'appendix', 'appendices', 'supplementary material'}:
                break
            ref_entries.append(s)

    if len(ref_entries) >= rules.min_references_count:
        checks.append(
            _check_item(
                'References',
                'Reference List Completeness',
                'pass',
                f'>= {rules.min_references_count} references',
                f'{len(ref_entries)} reference entries detected',
                'Reference count satisfies the configured journal minimum. Note: formatting completeness does not confirm that references are authentic; human editorial review verifies citation accuracy.',
            )
        )
    else:
        checks.append(
            _check_item(
                'References',
                'Reference List Completeness',
                'fail',
                f'>= {rules.min_references_count} references',
                f'{len(ref_entries)} reference entries detected',
                'Reference list has fewer entries than required or could not be located under a "References" heading.',
                f'Include a dedicated "References" heading containing at least {rules.min_references_count} complete bibliographic entries.',
            )
        )

    # Citation style consistency & malformed entries
    style = rules.citation_style
    if ref_entries:
        malformed = []
        style_matches = 0
        for r_idx, entry in enumerate(ref_entries, start=1):
            has_year = bool(YEAR_RE.search(entry))
            if len(entry) < 28 or not has_year:
                malformed.append(f'Ref #{r_idx}')
            if style == 'IEEE' and IEEE_REF_RE.match(entry):
                style_matches += 1
            elif style == 'Vancouver' and VANCOUVER_REF_RE.match(entry):
                style_matches += 1
            elif style in {'APA', 'Harvard'} and has_year and not IEEE_REF_RE.match(entry):
                style_matches += 1

        ratio = style_matches / max(1, len(ref_entries))
        if ratio >= 0.8 and not malformed:
            checks.append(
                _check_item(
                    'References',
                    f'Citation Style Consistency ({style})',
                    'pass',
                    f'{style} formatting with publication years',
                    f'{style_matches}/{len(ref_entries)} entries match {style} pattern',
                    f'Reference list format aligns with {style} style. Authentic scholarly provenance still requires editorial verification.',
                )
            )
        else:
            issue_parts = []
            if ratio < 0.8:
                issue_parts.append(f'only {style_matches}/{len(ref_entries)} match {style} format')
            if malformed:
                issue_parts.append(f'potentially incomplete/missing year: {", ".join(malformed[:5])}')
            checks.append(
                _check_item(
                    'References',
                    f'Citation Style Consistency ({style})',
                    'warning' if ratio >= 0.5 else 'fail',
                    f'{style} style with complete bibliographic fields',
                    '; '.join(issue_parts),
                    'Some references appear malformed, incomplete, or inconsistent with the configured citation style.',
                    f'Reformat all references consistently in {style} style with author, title, venue, and publication year.',
                )
            )

    # In-text citations cross-check (Spec v2 Section 4)
    body_text = '\n'.join(paragraphs_text[: ref_start_idx if ref_start_idx is not None else len(paragraphs_text)])
    if rules.require_in_text_citations:
        if style in {'IEEE', 'Vancouver'}:
            found_cites = IEEE_IN_TEXT_RE.findall(body_text)
            cited_nums: set[int] = set()
            for tok in found_cites:
                inner = tok.strip('[]')
                for part in re.split(r'\s*,\s*', inner):
                    if '-' in part:
                        bounds = [b.strip() for b in part.split('-', 1)]
                        if len(bounds) == 2 and bounds[0].isdigit() and bounds[1].isdigit():
                            lo, hi = int(bounds[0]), int(bounds[1])
                            if lo <= hi and (hi - lo) <= 100:
                                cited_nums.update(range(lo, hi + 1))
                    elif part.isdigit():
                        cited_nums.add(int(part))
            out_of_range = sorted(n for n in cited_nums if n < 1 or (ref_entries and n > len(ref_entries)))
            uncited_refs = [
                n for n in range(1, len(ref_entries) + 1) if n not in cited_nums
            ] if (ref_entries and cited_nums) else []
        else:
            found_cites = AUTHOR_YEAR_IN_TEXT_RE.findall(body_text)
            out_of_range = []
            uncited_refs = []

        if found_cites and not out_of_range and len(uncited_refs) <= max(1, len(ref_entries) // 3):
            checks.append(
                _check_item(
                    'References',
                    'In-Text Citation Presence',
                    'pass',
                    f'{style} in-text citations matching reference list',
                    f'{len(found_cites)} in-text citation token(s) matched against {len(ref_entries)} reference(s)',
                    'In-text citations were detected and cross-checked against the reference list.',
                    severity='warning',
                    location='Manuscript body & References',
                )
            )
        elif found_cites:
            issues = []
            if out_of_range:
                issues.append(f'citation index out of reference range: {out_of_range[:5]}')
            if uncited_refs:
                issues.append(f'{len(uncited_refs)} reference(s) not cited in body (e.g. #{uncited_refs[:4]})')
            checks.append(
                _check_item(
                    'References',
                    'In-Text Citation Presence',
                    'warning',
                    f'Every in-text citation maps to 1..{len(ref_entries)} and references are cited in body',
                    '; '.join(issues),
                    'Cross-check detected mismatched or uncited reference entries.',
                    f'Ensure every in-text citation matches an entry in References and remove uncited references.',
                    severity='warning',
                    location='Manuscript body & References',
                )
            )
        else:
            checks.append(
                _check_item(
                    'References',
                    'In-Text Citation Presence',
                    'warning',
                    f'{style} in-text citations (e.g. [1] or (Author, 2025))',
                    'No matching in-text citations detected',
                    'Expected in-text citation markers were not detected in the manuscript body.',
                    f'Cite every item in the References list using {style} in-text citation format.',
                    severity='warning',
                    location='Manuscript body',
                )
            )

    return {
        'matched_sections': matched_sections,
        'missing_sections': missing_sections,
        'references_count': len(ref_entries),
        'references_list': ref_entries,
    }


def _serialize_omath_node(node) -> str:
    """Recursively convert an OOXML <m:oMath> subtree into clean readable math notation."""
    M_NS = '{http://schemas.openxmlformats.org/officeDocument/2006/math}'
    tag = node.tag.split('}')[-1]
    if tag == 't':
        return node.text or ''
    if tag == 'sSub':
        base = ''.join(_serialize_omath_node(c) for c in node.findall(f'{M_NS}e'))
        sub = ''.join(_serialize_omath_node(c) for c in node.findall(f'{M_NS}sub'))
        return f'{base}_{sub}'
    if tag == 'sSup':
        base = ''.join(_serialize_omath_node(c) for c in node.findall(f'{M_NS}e'))
        sup = ''.join(_serialize_omath_node(c) for c in node.findall(f'{M_NS}sup'))
        return f'{base}^{sup}'
    if tag == 'f':
        num = ''.join(_serialize_omath_node(c) for c in node.findall(f'{M_NS}num')).strip()
        den = ''.join(_serialize_omath_node(c) for c in node.findall(f'{M_NS}den')).strip()
        return f'({num} / {den})'
    if tag == 'nary':
        chr_el = node.find(f'.//{M_NS}chr')
        op = chr_el.get(f'{M_NS}val') if chr_el is not None else 'sum'
        sub = ''.join(_serialize_omath_node(c) for c in node.findall(f'{M_NS}sub')).strip()
        sup = ''.join(_serialize_omath_node(c) for c in node.findall(f'{M_NS}sup')).strip()
        body = ''.join(_serialize_omath_node(c) for c in node.findall(f'{M_NS}e')).strip()
        limits = f'[{sub}..{sup}]' if (sub or sup) else ''
        return f'{op}{limits} {body}'
    return ''.join(_serialize_omath_node(c) for c in node)


def _extract_omath_readable_text(p_elem) -> tuple[str, str]:
    """
    Extract a clean readable mathematical expression and optional equation number (e.g. '(1)')
    from a Word paragraph element containing Office Math (<m:oMath>).
    """
    omath_nodes = p_elem.findall('.//{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath')
    if not omath_nodes:
        return '', ''
    math_parts = [_serialize_omath_node(node).strip() for node in omath_nodes]
    expr = ' '.join(p for p in math_parts if p).strip()
    wt_text = ''.join(
        t.text for t in p_elem.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t') if t.text
    ).strip()
    eq_num_match = re.search(r'\(\d+[a-z]?\)', wt_text)
    eq_num = eq_num_match.group(0) if eq_num_match else ''
    return expr, eq_num


def _extract_blip_rids_from_p(p_elem) -> list[str]:
    """Return relationship IDs (r:embed) for all embedded images inside a paragraph XML element."""
    rids: list[str] = []
    for blip in p_elem.findall('.//{http://schemas.openxmlformats.org/drawingml/2006/main}blip'):
        rid = blip.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed')
        if rid:
            rids.append(rid)
    return rids


def _is_on(properties, name: str) -> bool:
    mark = properties.find(qn(name)) if properties is not None else None
    return mark is not None and mark.get(qn('w:val'), 'true') not in ('0', 'false', 'off')


def _is_invisible(run, hidden_styles: set[str]) -> bool:
    """Whether a reader of the Word file does not see this run: hidden, tiny, or white on white."""
    properties = run.find(qn('w:rPr'))
    if properties is None:
        return False
    style = properties.find(qn('w:rStyle'))
    if (
        _is_on(properties, 'w:vanish') or _is_on(properties, 'w:webHidden')
        or (style is not None and style.get(qn('w:val')) in hidden_styles)
    ):
        return True
    size = properties.find(qn('w:sz'))
    if size is not None and size.get(qn('w:val'), '').isdigit() and 0 < int(size.get(qn('w:val'))) <= 4:
        return True
    colour = properties.find(qn('w:color'))
    if colour is None or colour.get(qn('w:val'), '').upper() != 'FFFFFF':
        return False
    # White is readable on a dark ground, as in the head of a table.
    paragraph = next(run.iterancestors(qn('w:p')), None)
    on_ground = [properties, paragraph.find(qn('w:pPr')) if paragraph is not None else None]
    return next(run.iterancestors(qn('w:tbl')), None) is None and not any(
        place is not None and (place.find(qn('w:shd')) is not None or place.find(qn('w:highlight')) is not None)
        for place in on_ground
    )


def _visible_body(doc: Document):
    """A copy of the text without what the Word file does not show. The scan of hidden text reads the file itself."""
    body = deepcopy(doc.element.body)
    hidden_styles = {
        style.get(qn('w:styleId')) for style in doc.styles.element.findall(qn('w:style'))
        if _is_on(style.find(qn('w:rPr')), 'w:vanish')
    }
    for run in list(body.iter(qn('w:r'))):
        paragraph = next(run.iterancestors(qn('w:p')), None)
        style = paragraph.find(f'{qn("w:pPr")}/{qn("w:pStyle")}') if paragraph is not None else None
        if _is_invisible(run, hidden_styles) or (style is not None and style.get(qn('w:val')) in hidden_styles):
            run.getparent().remove(run)
    return body


# Headings with which the text of a paper begins. What comes before them and before the abstract is the title page.
_BODY_HEADINGS = {
    'introduction', 'related work', 'background', 'methodology', 'methods', 'materials and methods', 'results',
    'discussion', 'conclusion', 'conclusions',
}
_TITLE_PAGE_HEADINGS = {
    'affiliation', 'affiliations', 'author', 'authors', 'author affiliations', 'author details', 'author information',
    'author note', 'author notes', 'contact', 'contact details', 'corresponding author', 'corresponding authors',
    'correspondence', 'title page',
}


def _extract_structured_content_from_docx(doc: Document, manuscript) -> dict[str, Any]:
    """
    Extract clean structured sections, subheadings, paragraphs, Office Math equations,
    inline tables with matched captions, inline figures with matched captions, and references
    in exact document order for the official Publisher Branded PDF Engine.
    """
    from docx.table import Table as DocxTable
    from docx.text.paragraph import Paragraph as DocxParagraph

    sections: list[dict[str, Any]] = []
    current_heading = 'Introduction'
    current_blocks: list[dict[str, Any]] = []
    references: list[str] = []
    tables_data: list[list[list[str]]] = []
    figures_meta: list[dict[str, Any]] = []

    in_references = False
    seen_first_heading = False
    seen_body = False
    pending_table_caption = ''
    figure_counter = 0

    for child in _visible_body(doc):
        tag = child.tag.split('}')[-1]

        if tag == 'tbl':
            tbl = DocxTable(child, doc)
            rows_out = []
            for row in tbl.rows:
                rows_out.append([cell.text.strip() for cell in row.cells])
            if not rows_out:
                continue
            tables_data.append(rows_out)
            if seen_first_heading and not in_references:
                current_blocks.append(
                    {
                        'type': 'table',
                        'caption': pending_table_caption,
                        'rows': rows_out,
                    }
                )
            pending_table_caption = ''
            continue

        if tag != 'p':
            continue

        p = DocxParagraph(child, doc)
        txt = p.text.strip()
        style_name = (p.style.name or '').lower() if p.style else ''

        # Check for embedded inline images (even when paragraph text is empty!)
        blip_rids = _extract_blip_rids_from_p(child)
        if blip_rids and seen_first_heading and not in_references:
            for rid in blip_rids:
                fig_entry = {
                    'type': 'figure',
                    'figure_index': figure_counter,
                    'rel_id': rid,
                    'caption': '',
                }
                current_blocks.append(fig_entry)
                figures_meta.append({'figure_index': figure_counter, 'rel_id': rid, 'caption': ''})
                figure_counter += 1
            if not txt:
                continue

        # Check for Word Office Math (<m:oMath>) equation paragraphs
        eq_expr, eq_num = _extract_omath_readable_text(child)
        if eq_expr and seen_first_heading and not in_references:
            current_blocks.append(
                {
                    'type': 'equation',
                    'text': eq_expr,
                    'number': eq_num,
                }
            )
            continue

        if not txt:
            continue
        if 'title' in style_name:
            continue

        # Distinguish Heading 2 subheadings from Heading 1 top-level sections
        if style_name.startswith('heading 2') or style_name.startswith('heading 3'):
            if seen_first_heading and not in_references:
                current_blocks.append({'type': 'subheading', 'text': txt})
            continue

        is_heading_1 = style_name.startswith('heading') or (
            len(txt) <= 65
            and len(txt.split()) <= 6
            and _normalize_heading_label(txt)
            in {
                'abstract', 'keywords', 'introduction', 'related work', 'background',
                'methodology', 'methods', 'materials and methods', 'results', 'discussion',
                'conclusion', 'conclusions', 'acknowledgements', 'funding information',
                'conflict of interest', 'data availability', 'ethical approval', 'references',
            }
        )
        if is_heading_1:
            norm = _normalize_heading_label(txt)
            if norm in {'abstract', 'keywords'}:
                # Abstract and keywords are rendered in dedicated editorial header blocks
                if norm == 'abstract' and not seen_body:
                    # Headings before it belong to the title page, which can hold addresses and private notes.
                    sections, current_blocks, seen_first_heading = [], [], False
                    pending_table_caption = ''
                continue
            if not seen_first_heading and (
                norm in _TITLE_PAGE_HEADINGS or norm == _normalize_heading_label(manuscript.title)
            ):
                continue
            seen_body = seen_body or norm in _BODY_HEADINGS
            if seen_first_heading and current_blocks and not in_references:
                sections.append({'heading': current_heading, 'blocks': current_blocks})
            if norm in {'references', 'bibliography'}:
                in_references = True
                current_blocks = []
                pending_table_caption = ''
                continue
            in_references = False
            seen_first_heading = True
            current_heading = txt
            current_blocks = []
            pending_table_caption = ''
            continue

        if in_references:
            references.append(txt)
        elif seen_first_heading:
            # Table captions appear right above a table: attach directly to the upcoming table block
            if TABLE_CAPTION_RE.match(txt):
                pending_table_caption = txt
                continue

            # Figure captions appear right below an embedded image: attach directly to the preceding figure block
            if FIGURE_CAPTION_RE.match(txt):
                if current_blocks and current_blocks[-1].get('type') == 'figure' and not current_blocks[-1].get('caption'):
                    current_blocks[-1]['caption'] = txt
                    if figures_meta:
                        figures_meta[-1]['caption'] = txt
                else:
                    current_blocks.append({'type': 'caption', 'text': txt})
                continue

            # Flush any dangling table caption if no table followed
            if pending_table_caption:
                current_blocks.append({'type': 'caption', 'text': pending_table_caption})
                pending_table_caption = ''

            # Table footnotes right after a table block
            if current_blocks and current_blocks[-1].get('type') == 'table' and (
                txt.lower().startswith(('note:', 'abbreviations:', 'source:'))
            ):
                current_blocks[-1]['footnote'] = txt
                continue

            current_blocks.append({'type': 'paragraph', 'text': txt})

    if seen_first_heading and current_blocks and not in_references:
        sections.append({'heading': current_heading, 'blocks': current_blocks})

    return {
        'title': manuscript.title,
        'abstract': manuscript.abstract,
        'keywords': manuscript.keyword_list(),
        'sections': sections,
        'tables': tables_data,
        'figures': figures_meta,
        'references': references,
    }


STRICT_OOXML_REPLACEMENTS: tuple[tuple[bytes, bytes], ...] = (
    (
        b'http://purl.oclc.org/ooxml/officeDocument/relationships/',
        b'http://schemas.openxmlformats.org/officeDocument/2006/relationships/',
    ),
    (
        b'http://purl.oclc.org/ooxml/officeDocument/relationships',
        b'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
    ),
    (
        b'http://purl.oclc.org/ooxml/wordprocessingml/main',
        b'http://schemas.openxmlformats.org/wordprocessingml/2006/main',
    ),
    (
        b'http://purl.oclc.org/ooxml/drawingml/main',
        b'http://schemas.openxmlformats.org/drawingml/2006/main',
    ),
    (
        b'http://purl.oclc.org/ooxml/drawingml/wordprocessingDrawing',
        b'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing',
    ),
    (
        b'http://purl.oclc.org/ooxml/drawingml/picture',
        b'http://schemas.openxmlformats.org/drawingml/2006/picture',
    ),
    (
        b'http://purl.oclc.org/ooxml/officeDocument/math',
        b'http://schemas.openxmlformats.org/officeDocument/2006/math',
    ),
    (
        b'http://purl.oclc.org/ooxml/officeDocument/extendedProperties',
        b'http://schemas.openxmlformats.org/officeDocument/2006/extended-properties',
    ),
    (
        b'http://purl.oclc.org/ooxml/officeDocument/customProperties',
        b'http://schemas.openxmlformats.org/officeDocument/2006/custom-properties',
    ),
    (
        b'http://purl.oclc.org/ooxml/officeDocument/docPropsVTypes',
        b'http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes',
    ),
)


class InvalidDocxUploadError(ValueError):
    """Raised when an uploaded .docx file is corrupted, password-protected, or not a Word document."""


def _normalize_strict_ooxml_bytes(raw_bytes: bytes) -> bytes | None:
    """Convert Strict Open XML (.docx) namespaces to Transitional OOXML in memory for python-docx."""
    try:
        src_zip = zipfile.ZipFile(io.BytesIO(raw_bytes), 'r')
    except zipfile.BadZipFile:
        return None

    with src_zip:
        names = src_zip.namelist()
        if not any(n.endswith('.rels') or n.endswith('.xml') for n in names):
            return None

        has_strict = False
        out_buf = io.BytesIO()
        with zipfile.ZipFile(out_buf, 'w', compression=zipfile.ZIP_DEFLATED) as dst_zip:
            for item in src_zip.infolist():
                data = src_zip.read(item.filename)
                if item.filename.endswith(('.rels', '.xml')) and b'http://purl.oclc.org/ooxml/' in data:
                    has_strict = True
                    for old_ns, new_ns in STRICT_OOXML_REPLACEMENTS:
                        data = data.replace(old_ns, new_ns)
                dst_zip.writestr(item, data)

        return out_buf.getvalue() if has_strict else None


MAX_DOCX_ZIP_MEMBERS = 500
MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB ceiling to block ZIP bombs
MAX_PDF_INSPECT_PAGES = 250


def _inspect_zip_safety(raw_bytes: bytes) -> None:
    """Reject ZIP-bomb or overly dense OOXML archives before decompressing XML into RAM."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), 'r') as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCX_ZIP_MEMBERS:
                raise InvalidDocxUploadError(
                    f'Uploaded .docx archive contains too many embedded entries ({len(infos)} > {MAX_DOCX_ZIP_MEMBERS}).'
                )
            total_uncompressed = sum(max(0, info.file_size) for info in infos)
            if total_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise InvalidDocxUploadError(
                    'Uploaded .docx archive exceeds the 100 MB decompressed safety limit. '
                    'Please compress oversized embedded images and re-save your manuscript.'
                )
            compressed_size = max(1, len(raw_bytes))
            if total_uncompressed > 20 * 1024 * 1024 and (total_uncompressed / compressed_size) > 100:
                raise InvalidDocxUploadError(
                    'Uploaded .docx archive was rejected due to an unsafe compression ratio.'
                )
            for info in infos:
                # Word never writes a document type. One can hide entities that grow or point to other files.
                if info.filename.lower().endswith(('.xml', '.rels')) and b'<!DOCTYPE' in zf.read(info).replace(b'\0', b''):
                    raise InvalidDocxUploadError(
                        'The uploaded .docx file contains code that a Word document does not need. '
                        'Please open it in Microsoft Word and save it again as "Word Document (.docx)".'
                    )
    except InvalidDocxUploadError:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError) as exc:
        raise InvalidDocxUploadError(
            'The uploaded .docx file is corrupted, password-protected, or not a valid ZIP-based Word document. '
            'Please open it in Microsoft Word and save it again as "Word Document (.docx)".'
        ) from exc


def open_docx_safely(raw_bytes: bytes, filename: str = '') -> tuple[Document, bool]:
    """
    Open a Word .docx package safely, enforcing ZIP-bomb guards, macro rejection,
    and automatically normalizing Strict Open XML (.docx) if needed.
    Returns (Document, was_strict_ooxml_normalized).
    Raises InvalidDocxUploadError with an actionable message if the file is not a valid Word .docx.
    """
    from publishing.services.lifecycle import has_docx_macros

    if not raw_bytes:
        raise InvalidDocxUploadError('The uploaded .docx file is empty.')

    _inspect_zip_safety(raw_bytes)

    if has_docx_macros(raw_bytes, filename=filename):
        raise InvalidDocxUploadError(
            'Macro-enabled Word documents (.docm or files containing VBA macros) are not permitted for security reasons. '
            'Please save the manuscript as a standard macro-free "Word Document (.docx)" and re-upload.'
        )

    try:
        return Document(io.BytesIO(raw_bytes)), False
    except (KeyError, PackageNotFoundError, zipfile.BadZipFile, ValueError, SyntaxError) as exc:
        # Attempt Strict Open XML (.docx) automatic namespace normalization before failing
        normalized = _normalize_strict_ooxml_bytes(raw_bytes)
        if normalized is not None:
            try:
                return Document(io.BytesIO(normalized)), True
            except Exception:
                pass

        # Diagnose common upload mistakes to give researchers a clear, helpful message
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), 'r') as zf:
                names = set(zf.namelist())
            if any(n.startswith('xl/') for n in names):
                raise InvalidDocxUploadError(
                    'The uploaded file appears to be an Excel spreadsheet (.xlsx), not a Microsoft Word (.docx) manuscript.'
                ) from exc
            if any(n.startswith('ppt/') for n in names):
                raise InvalidDocxUploadError(
                    'The uploaded file appears to be a PowerPoint presentation (.pptx), not a Microsoft Word (.docx) manuscript.'
                ) from exc
            if 'content.xml' in names and 'mimetype' in names:
                raise InvalidDocxUploadError(
                    'The uploaded file appears to be an OpenDocument (.odt) file renamed to .docx. Please export as Microsoft Word Document (.docx).'
                ) from exc
        except zipfile.BadZipFile:
            raise InvalidDocxUploadError(
                'The uploaded .docx file is corrupted, password-protected, or not a valid ZIP-based Word document. '
                'Please open it in Microsoft Word and save it again as "Word Document (.docx)".'
            ) from exc

        raise InvalidDocxUploadError(
            'The uploaded .docx file is missing required Word document structure (word/document.xml relationship). '
            'Please open the manuscript in Microsoft Word, Google Docs, or LibreOffice and save/export it as a standard "Word Document (.docx)".'
        ) from exc


def _inspect_docx(version: ManuscriptVersion, rules: TemplateFormattingRule) -> tuple[list[dict[str, str]], dict[str, Any], str, dict[str, Any]]:
    version.manuscript_file.open('rb')
    try:
        doc_bytes = version.manuscript_file.read()
    finally:
        version.manuscript_file.close()

    checks: list[dict[str, str]] = []
    try:
        doc, was_strict = open_docx_safely(doc_bytes)
    except InvalidDocxUploadError as exc:
        checks.append(
            _check_item(
                'Document Format',
                'DOCX Package Integrity',
                'fail',
                'Valid Microsoft Word (.docx) Open XML document',
                'Unreadable or invalid .docx package',
                str(exc),
                'Re-save your manuscript as a standard "Word Document (.docx)" (not password-protected or renamed from another format) and re-upload.',
            )
        )
        extracted_structure = {
            'title': version.manuscript.title,
            'abstract': version.manuscript.abstract,
            'keywords': version.manuscript.keyword_list(),
            'sections': [],
            'tables': [],
            'references': [],
        }
        return checks, {'error': str(exc)}, '', extracted_structure

    if was_strict:
        checks.append(
            _check_item(
                'Document Format',
                'Strict Open XML Normalization',
                'warning',
                'Standard Word Document (.docx / Transitional OOXML)',
                'Strict Open XML (.docx) automatically normalized for verification',
                'Your manuscript was saved in Strict Open XML format. Our engine normalized it for inspection, but standard Word Document (.docx) is recommended for full cross-platform publishing compatibility.',
                'When preparing revisions, use "Save As -> Word Document (.docx)" rather than "Strict Open XML Document".',
            )
        )

    sec = doc.sections[0]
    page_w_cm = _emu_to_cm(sec.page_width)
    page_h_cm = _emu_to_cm(sec.page_height)
    exp_w, exp_h = (21.59, 27.94) if rules.paper_size == TemplateFormattingRule.PaperSize.LETTER else (21.0, 29.7)

    # 1. Paper dimensions
    if abs(page_w_cm - exp_w) <= 0.45 and abs(page_h_cm - exp_h) <= 0.45:
        checks.append(
            _check_item(
                'Page Setup',
                'Paper Dimensions',
                'pass',
                f'{rules.paper_size} ({exp_w} x {exp_h} cm)',
                f'{page_w_cm} x {page_h_cm} cm',
                'Document page size matches the journal template specification.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Page Setup',
                'Paper Dimensions',
                'fail',
                f'{rules.paper_size} ({exp_w} x {exp_h} cm)',
                f'{page_w_cm} x {page_h_cm} cm',
                'Page dimensions do not match the configured journal paper size.',
                f'Set page size to {rules.get_paper_size_display()} in Word Page Setup.',
            )
        )

    # 2. Page margins
    m_top = _emu_to_cm(sec.top_margin)
    m_bot = _emu_to_cm(sec.bottom_margin)
    m_left = _emu_to_cm(sec.left_margin)
    m_right = _emu_to_cm(sec.right_margin)
    tol = float(rules.margin_tolerance_cm)
    margin_diffs = []
    for label, actual, expected in (
        ('Top', m_top, float(rules.margin_top_cm)),
        ('Bottom', m_bot, float(rules.margin_bottom_cm)),
        ('Left', m_left, float(rules.margin_left_cm)),
        ('Right', m_right, float(rules.margin_right_cm)),
    ):
        if abs(actual - expected) > tol:
            margin_diffs.append(f'{label} {actual}cm (expected {expected}cm)')

    if not margin_diffs:
        checks.append(
            _check_item(
                'Page Setup',
                'Page Margins',
                'pass',
                f'T:{rules.margin_top_cm} B:{rules.margin_bottom_cm} L:{rules.margin_left_cm} R:{rules.margin_right_cm} cm',
                f'T:{m_top} B:{m_bot} L:{m_left} R:{m_right} cm',
                'All four page margins conform to the configured template tolerances.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Page Setup',
                'Page Margins',
                'fail',
                f'T:{rules.margin_top_cm} B:{rules.margin_bottom_cm} L:{rules.margin_left_cm} R:{rules.margin_right_cm} cm',
                '; '.join(margin_diffs),
                'One or more page margins deviate beyond the journal tolerance.',
                f'Adjust margins to Top {rules.margin_top_cm} cm, Bottom {rules.margin_bottom_cm} cm, Left {rules.margin_left_cm} cm, Right {rules.margin_right_cm} cm.',
            )
        )

    # 3. Column layout
    actual_cols = _detect_docx_columns(sec)
    if actual_cols == rules.columns_count:
        checks.append(
            _check_item(
                'Page Setup',
                'Column Layout',
                'pass',
                f'{rules.columns_count} column(s)',
                f'{actual_cols} column(s)',
                'Document column layout matches journal specification.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Page Setup',
                'Column Layout',
                'fail',
                f'{rules.columns_count} column(s)',
                f'{actual_cols} column(s)',
                'Column count does not match the template configuration.',
                f'Format the manuscript body using {rules.columns_count} column(s).',
            )
        )

    # 4. Page numbering
    has_pg_num = _has_docx_page_numbers(doc)
    if not rules.require_page_numbers or has_pg_num:
        checks.append(
            _check_item(
                'Page Setup',
                'Page Numbering',
                'pass',
                'Page number field present' if rules.require_page_numbers else 'Optional',
                'Detected in header/footer' if has_pg_num else 'Not required',
                'Page numbering requirement is satisfied.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Page Setup',
                'Page Numbering',
                'fail',
                'Page numbering field in footer/header',
                'No PAGE field detected',
                'Automatic page numbering was not found in the document header or footer.',
                'Insert Word page numbers in the footer using Insert -> Page Number.',
            )
        )

    # Inspect paragraphs, fonts, sizes, heading styles, line spacing, spacing after, alignment, indentation
    font_counter: Counter[str] = Counter()
    body_size_counter: Counter[float] = Counter()
    line_spacings: list[float] = []
    space_after_vals: list[float] = []
    alignments: Counter[str] = Counter()
    excessive_indents = 0
    title_sizes: list[float] = []
    headings_found: list[str] = []
    heading_sizes: list[float] = []
    paragraphs_text: list[str] = []
    figure_captions: list[str] = []
    table_captions: list[str] = []

    for p_idx, p in enumerate(doc.paragraphs):
        txt = p.text.strip()
        if not txt:
            continue
        paragraphs_text.append(txt)
        style_name = (p.style.name or 'Normal') if p.style else 'Normal'
        style_lower = style_name.lower()

        if FIGURE_CAPTION_RE.match(txt):
            figure_captions.append(txt)
        if TABLE_CAPTION_RE.match(txt):
            table_captions.append(txt)

        is_title = 'title' in style_lower or p_idx == 0
        is_heading = style_lower.startswith('heading')
        if is_heading:
            headings_found.append(txt)

        for run in p.runs:
            if not run.text.strip():
                continue
            fname = _effective_run_font_name(run, p, doc)
            fsize = _effective_run_font_size(run, p, doc)
            if fname:
                font_counter[fname] += len(run.text.strip())
            if fsize is not None:
                if is_title and p_idx == 0:
                    title_sizes.append(fsize)
                elif is_heading:
                    heading_sizes.append(fsize)
                else:
                    body_size_counter[fsize] += len(run.text.strip())

        if not is_title and not is_heading and len(txt.split()) >= 6:
            ls = _effective_line_spacing(p, doc)
            if ls is not None:
                line_spacings.append(ls)
            sa = p.paragraph_format.space_after
            if sa is not None and hasattr(sa, 'pt'):
                space_after_vals.append(round(sa.pt, 1))
            if p.alignment == WD_ALIGN_PARAGRAPH.JUSTIFY:
                alignments['justify'] += 1
            elif p.alignment == WD_ALIGN_PARAGRAPH.LEFT or p.alignment is None:
                alignments['left'] += 1
            elif p.alignment == WD_ALIGN_PARAGRAPH.CENTER:
                alignments['center'] += 1
            elif p.alignment == WD_ALIGN_PARAGRAPH.RIGHT:
                alignments['right'] += 1

            fi = p.paragraph_format.first_line_indent
            if fi is not None and _emu_to_cm(fi) > float(rules.max_first_line_indent_cm):
                excessive_indents += 1

    # 5. Font family check
    allowed_fonts = [f.lower() for f in rules.allowed_fonts_list()]
    dominant_font = font_counter.most_common(1)[0][0] if font_counter else 'Unknown'
    disallowed_fonts = [f for f, cnt in font_counter.items() if f.lower() not in allowed_fonts and cnt >= 25]
    if dominant_font.lower() in allowed_fonts and not disallowed_fonts:
        checks.append(
            _check_item(
                'Typography',
                'Font Family Compliance',
                'pass',
                rules.allowed_font_families,
                f'Dominant: {dominant_font}',
                'Manuscript typography uses the configured journal font family.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Typography',
                'Font Family Compliance',
                'fail',
                rules.allowed_font_families,
                f'Dominant: {dominant_font}' + (f'; non-compliant fonts: {", ".join(disallowed_fonts[:4])}' if disallowed_fonts else ''),
                'Document uses font families outside the journal template specification.',
                f'Select all manuscript text and apply {rules.allowed_font_families}.',
            )
        )

    # 6. Body font size check
    dominant_body_pt = body_size_counter.most_common(1)[0][0] if body_size_counter else None
    exp_body_pt = float(rules.body_font_size_pt)
    tol_pt = float(rules.body_font_tolerance_pt)
    if dominant_body_pt is not None and abs(dominant_body_pt - exp_body_pt) <= tol_pt:
        checks.append(
            _check_item(
                'Typography',
                'Body Font Size',
                'pass',
                f'{exp_body_pt:g} pt (+/- {tol_pt:g} pt)',
                f'{dominant_body_pt:g} pt',
                'Body text font size matches the template specification.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Typography',
                'Body Font Size',
                'fail',
                f'{exp_body_pt:g} pt (+/- {tol_pt:g} pt)',
                f'{dominant_body_pt:g} pt' if dominant_body_pt is not None else 'Not explicitly set',
                'Body text size deviates from the required journal font size.',
                f'Set Normal body text to {exp_body_pt:g} pt.',
            )
        )

    # 7. Title formatting check
    detected_title_pt = max(title_sizes) if title_sizes else None
    exp_title_pt = float(rules.title_font_size_pt)
    if detected_title_pt is not None and abs(detected_title_pt - exp_title_pt) <= 1.0:
        checks.append(
            _check_item(
                'Typography',
                'Paper Title Formatting',
                'pass',
                f'{exp_title_pt:g} pt Title style',
                f'{detected_title_pt:g} pt',
                'Paper title font size conforms to the template.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Typography',
                'Paper Title Formatting',
                'fail',
                f'{exp_title_pt:g} pt Title style',
                f'{detected_title_pt:g} pt' if detected_title_pt is not None else 'Not detected',
                'Paper title font size does not match the template specification.',
                f'Format the manuscript title at {exp_title_pt:g} pt bold using the Title style.',
            )
        )

    # 8. Heading styles check
    if len(headings_found) >= 3:
        checks.append(
            _check_item(
                'Typography',
                'Structured Heading Styles',
                'pass',
                'Word Heading 1 / Heading 2 styles for major sections',
                f'{len(headings_found)} styled headings detected',
                'Manuscript uses structured Word heading styles.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Typography',
                'Structured Heading Styles',
                'warning',
                'Word Heading 1 / Heading 2 styles for major sections',
                f'{len(headings_found)} styled heading(s) detected',
                'Few built-in Word Heading styles were detected; manual bold text may have been used.',
                f'Apply Word Heading 1 ({rules.heading1_font_size_pt:g} pt) and Heading 2 ({rules.heading2_font_size_pt:g} pt) styles to section titles.',
            )
        )

    # 9. Line spacing & paragraph spacing
    exp_ls = float(rules.line_spacing)
    ls_tol = float(rules.line_spacing_tolerance)
    avg_ls = round(sum(line_spacings) / len(line_spacings), 2) if line_spacings else None
    if avg_ls is not None and abs(avg_ls - exp_ls) <= ls_tol:
        checks.append(
            _check_item(
                'Spacing & Alignment',
                'Line Spacing',
                'pass',
                f'{exp_ls:g} (+/- {ls_tol:g})',
                f'{avg_ls:g}',
                'Body paragraph line spacing matches the journal template.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Spacing & Alignment',
                'Line Spacing',
                'fail' if avg_ls is not None else 'warning',
                f'{exp_ls:g} (+/- {ls_tol:g})',
                f'{avg_ls:g}' if avg_ls is not None else 'Default Word spacing (unspecified)',
                'Line spacing does not match the required template spacing.',
                f'Configure body paragraph line spacing to {exp_ls:g}.',
            )
        )

    # 10. Alignment & indentation
    dom_align = alignments.most_common(1)[0][0] if alignments else 'left'
    pref_align = rules.preferred_alignment
    if (pref_align == 'any' or dom_align == pref_align) and excessive_indents == 0:
        checks.append(
            _check_item(
                'Spacing & Alignment',
                'Text Alignment & Paragraph Indentation',
                'pass',
                f'{rules.get_preferred_alignment_display()}, indent <= {rules.max_first_line_indent_cm} cm',
                f'Dominant: {dom_align}; excessive indents: {excessive_indents}',
                'Body alignment and paragraph indentation comply with template rules.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Spacing & Alignment',
                'Text Alignment & Paragraph Indentation',
                'warning',
                f'{rules.get_preferred_alignment_display()}, indent <= {rules.max_first_line_indent_cm} cm',
                f'Dominant: {dom_align}; excessive indents: {excessive_indents}',
                'Body text alignment or paragraph indentation differs from the journal preference.',
                f'Set body paragraphs to {rules.get_preferred_alignment_display()} and keep first-line indents <= {rules.max_first_line_indent_cm} cm.',
            )
        )

    # 11. Tables & Table Captions
    table_count = len(doc.tables)
    if table_count == 0:
        checks.append(
            _check_item(
                'Tables & Figures',
                'Table Formatting & Captions',
                'pass',
                'Numbered captions when tables are present',
                '0 tables in manuscript',
                'No tables detected; table caption check not triggered.',
            )
        )
    elif not rules.require_table_captions or len(table_captions) >= table_count:
        checks.append(
            _check_item(
                'Tables & Figures',
                'Table Formatting & Captions',
                'pass',
                f'>= {table_count} numbered Table caption(s)',
                f'{table_count} table(s), {len(table_captions)} numbered caption(s)',
                'All embedded tables have corresponding numbered captions.',
            )
        )
    else:
        checks.append(
            _check_item(
                'Tables & Figures',
                'Table Formatting & Captions',
                'fail',
                f'>= {table_count} numbered Table caption(s)',
                f'{table_count} table(s), only {len(table_captions)} numbered caption(s)',
                'One or more tables are missing a numbered caption (e.g., "Table 1. ...").',
                'Add a descriptive numbered caption directly above every table.',
            )
        )

    # 12. Embedded Images, Captions & DPI Resolution
    images_info = _extract_docx_images_info(doc)
    if not images_info:
        checks.append(
            _check_item(
                'Tables & Figures',
                'Figures, Captions & Image Resolution',
                'pass',
                f'>= {rules.min_image_dpi} DPI and numbered Figure captions when images exist',
                '0 embedded images detected',
                'No embedded inline images detected in the DOCX file.',
            )
        )
    else:
        low_res = [
            img
            for img in images_info
            if (img['effective_dpi'] is not None and img['effective_dpi'] < rules.min_image_dpi)
            or (img['pixel_width'] is not None and img['pixel_width'] < rules.min_image_width_px)
        ]
        missing_fig_caps = rules.require_figure_captions and len(figure_captions) < len(images_info)
        if not low_res and not missing_fig_caps:
            checks.append(
                _check_item(
                    'Tables & Figures',
                    'Figures, Captions & Image Resolution',
                    'pass',
                    f'>= {rules.min_image_dpi} DPI, >= {rules.min_image_width_px}px, numbered captions',
                    f'{len(images_info)} image(s) passed resolution & caption checks',
                    'All embedded figures meet resolution quality and numbered caption requirements.',
                )
            )
        else:
            problems = []
            if low_res:
                problems.append(
                    f'{len(low_res)} low-resolution image(s) below {rules.min_image_dpi} DPI / {rules.min_image_width_px}px'
                )
            if missing_fig_caps:
                problems.append(f'{len(images_info)} image(s) vs {len(figure_captions)} numbered Figure caption(s)')
            checks.append(
                _check_item(
                    'Tables & Figures',
                    'Figures, Captions & Image Resolution',
                    'fail' if missing_fig_caps else 'warning',
                    f'>= {rules.min_image_dpi} DPI, >= {rules.min_image_width_px}px, numbered captions',
                    '; '.join(problems),
                    'Figure quality or caption requirements need attention.',
                    f'Replace low-resolution images with >= {rules.min_image_dpi} DPI graphics and include numbered captions (e.g., "Figure 1. ...") below every image.',
                )
            )

    # 13. DOCX Tracked Changes, Textboxes & Footnotes Hygiene (Spec v2 Section 4)
    tracked_ins = len(doc.element.body.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}ins'))
    tracked_del = len(doc.element.body.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}del'))
    textbox_count = len(doc.element.body.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}txbxContent'))
    footnotes_count = 0
    try:
        with zipfile.ZipFile(io.BytesIO(doc_bytes), 'r') as zf:
            if 'word/footnotes.xml' in zf.namelist():
                fn_xml = zf.read('word/footnotes.xml').decode('utf-8', errors='ignore')
                # Standard Word documents have 2 separator footnotes (id -1 and 0); user footnotes have positive ids
                footnotes_count = len(FOOTNOTE_RE.findall(fn_xml))
    except Exception:
        pass

    if tracked_ins or tracked_del:
        checks.append(
            _check_item(
                'Document Hygiene',
                'Tracked Changes & Markup Cleanliness',
                'warning',
                'Clean manuscript with tracked changes accepted/resolved',
                f'{tracked_ins} insertion(s) and {tracked_del} deletion(s) active in XML',
                'Unresolved Word Tracked Changes were detected in the primary manuscript file.',
                'Accept all final edits in Word before uploading the clean manuscript; upload marked-up copies in the Tracked-Changes Revision field.',
                severity='warning',
                location='Document body XML (w:ins / w:del)',
            )
        )
    if textbox_count > 0:
        checks.append(
            _check_item(
                'Document Hygiene',
                'Floating Textbox Usage',
                'warning',
                'Avoid floating textboxes for body prose or captions',
                f'{textbox_count} floating textbox(es) detected',
                'Floating Word textboxes can reflow unpredictably during publisher typesetting.',
                'Move caption or callout text into normal body paragraphs or inline tables where possible.',
                severity='info',
                location='Document body XML (w:txbxContent)',
            )
        )

    # 14. Shared structural, authorship, and reference checks
    struct_summary = _check_sections_and_references(
        paragraphs_text=paragraphs_text,
        headings_found=headings_found,
        rules=rules,
        manuscript=version.manuscript,
        checks=checks,
    )

    extracted_structure = _extract_structured_content_from_docx(doc, version.manuscript)
    full_text = '\n\n'.join(paragraphs_text)

    # 15. Security, Hidden Text & AI Prompt-Injection Hygiene (Spec v2 Rules 10 & Section 13)
    from publishing.services.lifecycle import scan_document_security_and_hidden_text

    sec_warnings = scan_document_security_and_hidden_text(doc_bytes, 'docx', full_text)
    if sec_warnings:
        has_blocking_sec = any(w.get('severity') == 'blocking' for w in sec_warnings)
        checks.append(
            _check_item(
                'Security & Integrity',
                'Hidden Text & Prompt-Injection Hygiene',
                'fail' if has_blocking_sec else 'warning',
                'No concealed white/vanished text or adversarial AI instructions',
                '; '.join(w['summary'] for w in sec_warnings[:3]),
                'Suspicious hidden text or prompt-injection phrasing was detected and logged for editorial inspection.',
                'Remove hidden text runs, invisible fonts, and any non-scholarly directives from the manuscript file.',
                severity='blocking' if has_blocking_sec else 'warning',
                location='Word document XML runs',
            )
        )

    metadata = {
        'page_size_cm': [page_w_cm, page_h_cm],
        'margins_cm': {'top': m_top, 'bottom': m_bot, 'left': m_left, 'right': m_right},
        'columns_count': actual_cols,
        'dominant_font': dominant_font,
        'dominant_body_pt': dominant_body_pt,
        'avg_line_spacing': avg_ls,
        'tables_count': table_count,
        'images_count': len(images_info),
        'images_info': images_info,
        'tracked_changes_count': tracked_ins + tracked_del,
        'textbox_count': textbox_count,
        'footnotes_count': footnotes_count,
        'security_warnings': sec_warnings,
        'word_count': len(full_text.split()),
        'references_count': struct_summary['references_count'],
        'matched_sections': struct_summary['matched_sections'],
        'missing_sections': struct_summary['missing_sections'],
    }
    return checks, metadata, full_text, extracted_structure


def _inspect_pdf(version: ManuscriptVersion, rules: TemplateFormattingRule) -> tuple[list[dict[str, Any]], dict[str, Any], str, dict[str, Any]]:
    version.manuscript_file.open('rb')
    try:
        pdf_bytes = version.manuscript_file.read()
    finally:
        version.manuscript_file.close()

    checks: list[dict[str, Any]] = []
    truncated_pdf = False
    total_pdf_pages = 0
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        if reader.is_encrypted:
            raise ValueError('The uploaded PDF is password-protected or encrypted.')
        total_pdf_pages = len(reader.pages)
        inspect_limit = min(total_pdf_pages, MAX_PDF_INSPECT_PAGES)
        truncated_pdf = total_pdf_pages > MAX_PDF_INSPECT_PAGES
        pages_text: list[str] = []
        for idx in range(inspect_limit):
            pages_text.append(reader.pages[idx].extract_text() or '')
    except Exception as exc:
        checks.append(
            _check_item(
                'Document Format',
                'PDF Package Integrity',
                'fail',
                'Readable, unencrypted PDF manuscript',
                'Unreadable or encrypted PDF',
                f'Could not read the uploaded PDF manuscript: {exc}',
                'Export an unencrypted standard PDF or upload the editable Microsoft Word (.docx) manuscript.',
                severity='blocking',
                location='PDF container',
            )
        )
        extracted_structure = {
            'title': version.manuscript.title,
            'abstract': version.manuscript.abstract,
            'keywords': version.manuscript.keyword_list(),
            'sections': [],
            'tables': [],
            'references': [],
        }
        return checks, {'error': str(exc)}, '', extracted_structure

    if truncated_pdf:
        checks.append(
            _check_item(
                'Document Format',
                'Large PDF Page Inspection Limit',
                'warning',
                f'Up to {MAX_PDF_INSPECT_PAGES} pages automatically inspected',
                f'{total_pdf_pages} pages submitted (first {MAX_PDF_INSPECT_PAGES} inspected)',
                'Manuscript exceeds the automated PDF page inspection ceiling; remaining pages require editorial check.',
                'Submit concise manuscripts or place bulky appendices in Supplementary Files.',
                severity='warning',
                location=f'Pages {MAX_PDF_INSPECT_PAGES + 1}..{total_pdf_pages}',
            )
        )

    full_text = '\n\n'.join(pages_text)
    lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]

    # Detect scanned / image-only PDFs (Spec v2 Section 4 & Section 14)
    avg_chars_per_page = len(full_text.strip()) / max(1, len(pages_text))
    is_scanned_pdf = total_pdf_pages > 0 and avg_chars_per_page < 50
    if is_scanned_pdf:
        checks.append(
            _check_item(
                'Document Format',
                'Scanned / Image-Only PDF Detection',
                'fail',
                'Searchable text layer (>= 50 characters per page)',
                f'Average {round(avg_chars_per_page, 1)} extractable chars/page across {total_pdf_pages} page(s)',
                'This PDF appears to be a scanned image without an embedded text layer; automated structural checks and screening cannot inspect it reliably.',
                'Export a text-based PDF directly from Microsoft Word/LaTeX or upload the editable .docx manuscript.',
                severity='blocking',
                location='All PDF pages',
            )
        )

    # Page dimensions from first page
    if reader.pages:
        box = reader.pages[0].mediabox
        page_w_cm = round(float(box.width) / POINTS_PER_CM, 2)
        page_h_cm = round(float(box.height) / POINTS_PER_CM, 2)
    else:
        page_w_cm, page_h_cm = 0.0, 0.0

    exp_w, exp_h = (21.59, 27.94) if rules.paper_size == TemplateFormattingRule.PaperSize.LETTER else (21.0, 29.7)
    if abs(page_w_cm - exp_w) <= 0.5 and abs(page_h_cm - exp_h) <= 0.5:
        checks.append(
            _check_item(
                'Page Setup',
                'PDF Paper Dimensions',
                'pass',
                f'{rules.paper_size} ({exp_w} x {exp_h} cm)',
                f'{page_w_cm} x {page_h_cm} cm',
                'PDF page size conforms to the configured journal paper size.',
                severity='blocking',
                location='Page 1 MediaBox',
            )
        )
    else:
        checks.append(
            _check_item(
                'Page Setup',
                'PDF Paper Dimensions',
                'fail',
                f'{rules.paper_size} ({exp_w} x {exp_h} cm)',
                f'{page_w_cm} x {page_h_cm} cm',
                'PDF page dimensions do not match the journal template.',
                f'Export your manuscript on {rules.get_paper_size_display()} paper.',
                severity='blocking',
                location='Page 1 MediaBox',
            )
        )

    checks.append(
        _check_item(
            'Document Format',
            'PDF Deep-Style Inspection Limitation',
            'warning',
            'Editable Microsoft Word (.docx) preferred for full deep-style verification',
            'PDF uploaded (partial check coverage)',
            'PDF files cannot reliably expose Word heading styles, exact margin definitions, paragraph line-spacing multipliers, or source image DPI; uncheckable rules are marked Not Verifiable.',
            'Upload the editable .docx manuscript prepared from the official template for 100% check coverage.',
            severity='warning',
            location='PDF format limitation',
        )
    )

    # Honest `not_verifiable` records for properties that cannot be reliably recovered from PDF (Spec v2 Section 4)
    for cat, chk_name, exp_str, msg in (
        (
            'Page Setup',
            'Page Margins',
            f'T:{rules.margin_top_cm} B:{rules.margin_bottom_cm} L:{rules.margin_left_cm} R:{rules.margin_right_cm} cm',
            'Exact Word margin definitions cannot be reliably recovered from flat PDF streams; marked Not Verifiable rather than Pass.',
        ),
        (
            'Spacing & Alignment',
            'Line Spacing',
            f'{float(rules.line_spacing):g} (+/- {float(rules.line_spacing_tolerance):g})',
            'Exact paragraph line-spacing multipliers cannot be reliably recovered from PDF; upload .docx for full inspection.',
        ),
        (
            'Typography',
            'Structured Heading Styles',
            'Word Heading 1 / Heading 2 styles for major sections',
            'Named Word paragraph styles are not preserved in untagged PDF files; marked Not Verifiable.',
        ),
        (
            'Tables & Figures',
            'Figures, Captions & Image Resolution',
            f'>= {rules.min_image_dpi} DPI and numbered Figure captions',
            'Effective embedded figure DPI inside PDF streams requires .docx source inspection; marked Not Verifiable.',
        ),
    ):
        checks.append(
            _check_item(
                cat,
                chk_name,
                'not_verifiable',
                exp_str,
                'Not verifiable in PDF submission',
                msg,
                'Upload the editable .docx manuscript for 100% check coverage.',
                severity='info',
                location='PDF format limitation',
            )
        )

    struct_summary = _check_sections_and_references(
        paragraphs_text=lines,
        headings_found=[],
        rules=rules,
        manuscript=version.manuscript,
        checks=checks,
    )

    from publishing.services.lifecycle import scan_document_security_and_hidden_text

    sec_warnings = scan_document_security_and_hidden_text(pdf_bytes, 'pdf', full_text)
    if sec_warnings:
        has_blocking_sec = any(w.get('severity') == 'blocking' for w in sec_warnings)
        checks.append(
            _check_item(
                'Security & Integrity',
                'Hidden Text & Prompt-Injection Hygiene',
                'fail' if has_blocking_sec else 'warning',
                'No adversarial AI prompt-injection text',
                '; '.join(w['summary'] for w in sec_warnings[:3]),
                'Suspicious instruction phrasing targeting automated reviewers or AI screeners was detected.',
                'Remove non-scholarly prompt directives from the manuscript.',
                severity='blocking' if has_blocking_sec else 'warning',
                location='PDF extracted text',
            )
        )

    extracted_structure = {
        'title': version.manuscript.title,
        'abstract': version.manuscript.abstract,
        'keywords': version.manuscript.keyword_list(),
        'sections': [{'heading': 'Manuscript Body', 'blocks': [{'type': 'paragraph', 'text': full_text[:30000]}]}],
        'tables': [],
        'references': struct_summary['references_list'],
    }
    metadata = {
        'page_size_cm': [page_w_cm, page_h_cm],
        'page_count': len(reader.pages),
        'is_scanned_pdf': is_scanned_pdf,
        'security_warnings': sec_warnings,
        'word_count': len(full_text.split()),
        'references_count': struct_summary['references_count'],
        'matched_sections': struct_summary['matched_sections'],
        'missing_sections': struct_summary['missing_sections'],
    }
    return checks, metadata, full_text, extracted_structure


def _apply_severities_and_score(
    checks: list[dict[str, Any]],
    rules: TemplateFormattingRule | None,
) -> dict[str, Any]:
    """Attach rule severities, compute weighted Spec v2 compliance score, check coverage %, and blocking failure count."""
    for c in checks:
        if rules is not None and c.get('status') != 'not_verifiable':
            configured = rules.severity_for_check(c.get('check_name', ''))
            # Preserve explicit security blocking severity if already raised
            if c.get('category') != 'Security & Integrity':
                c['severity'] = configured
        c.setdefault('weight', 1.0)
        c.setdefault('location', c.get('category', ''))

    passed = sum(1 for c in checks if c['status'] == 'pass')
    warnings = sum(1 for c in checks if c['status'] == 'warning')
    failed = sum(1 for c in checks if c['status'] == 'fail')
    not_verifiable = sum(1 for c in checks if c['status'] == 'not_verifiable')
    blocking_failed = sum(
        1 for c in checks if c['status'] == 'fail' and c.get('severity', 'blocking') == 'blocking'
    )

    checkable = [c for c in checks if c['status'] != 'not_verifiable']
    checkable_weight = sum(float(c.get('weight', 1.0)) for c in checkable)
    earned_weight = sum(
        float(c.get('weight', 1.0)) * (1.0 if c['status'] == 'pass' else (0.65 if c['status'] == 'warning' else 0.0))
        for c in checkable
    )
    score = round((earned_weight / checkable_weight) * 100.0, 2) if checkable_weight > 0 else 0.0
    coverage = round((len(checkable) / max(1, len(checks))) * 100.0, 2)

    return {
        'passed_count': passed,
        'warning_count': warnings,
        'failed_count': failed,
        'not_verifiable_count': not_verifiable,
        'blocking_failed_count': blocking_failed,
        'compliance_score_pct': score,
        'check_coverage_pct': coverage,
    }


def inspect_docx_bytes_against_rule(
    raw_bytes: bytes,
    rule: TemplateFormattingRule | None,
    filename: str = '',
    *,
    is_blank_template_self_test: bool = False,
) -> dict[str, Any]:
    """Inspect raw DOCX bytes directly against a TemplateFormattingRule (used by pre-activation blank template self-test)."""
    checks: list[dict[str, Any]] = []
    try:
        doc, _ = open_docx_safely(raw_bytes, filename=filename)
    except InvalidDocxUploadError as exc:
        checks.append(
            _check_item(
                'Document Format',
                'DOCX Package Integrity',
                'fail',
                'Valid macro-free Microsoft Word (.docx)',
                'Invalid or macro-enabled package',
                str(exc),
                severity='blocking',
            )
        )
        scored = _apply_severities_and_score(checks, rule)
        scored['checks'] = checks
        return scored

    if rule is None:
        checks.append(
            _check_item(
                'Template Rules',
                'Formatting Rules Configuration',
                'fail',
                'Attached TemplateFormattingRule',
                'No TemplateFormattingRule found',
                'Template has no linked TemplateFormattingRule.',
                severity='blocking',
            )
        )
        scored = _apply_severities_and_score(checks, None)
        scored['checks'] = checks
        return scored

    sec = doc.sections[0]
    page_w_cm = _emu_to_cm(sec.page_width)
    page_h_cm = _emu_to_cm(sec.page_height)
    exp_w, exp_h = (21.59, 27.94) if rule.paper_size == TemplateFormattingRule.PaperSize.LETTER else (21.0, 29.7)
    checks.append(
        _check_item(
            'Page Setup',
            'Paper Dimensions',
            'pass' if (abs(page_w_cm - exp_w) <= 0.45 and abs(page_h_cm - exp_h) <= 0.45) else 'fail',
            f'{rule.paper_size} ({exp_w} x {exp_h} cm)',
            f'{page_w_cm} x {page_h_cm} cm',
            'Paper dimensions verified against rule.',
        )
    )
    m_top, m_bot = _emu_to_cm(sec.top_margin), _emu_to_cm(sec.bottom_margin)
    m_left, m_right = _emu_to_cm(sec.left_margin), _emu_to_cm(sec.right_margin)
    tol = float(rule.margin_tolerance_cm)
    margins_ok = all(
        abs(a - b) <= tol
        for a, b in (
            (m_top, float(rule.margin_top_cm)),
            (m_bot, float(rule.margin_bottom_cm)),
            (m_left, float(rule.margin_left_cm)),
            (m_right, float(rule.margin_right_cm)),
        )
    )
    checks.append(
        _check_item(
            'Page Setup',
            'Page Margins',
            'pass' if margins_ok else 'fail',
            f'T:{rule.margin_top_cm} B:{rule.margin_bottom_cm} L:{rule.margin_left_cm} R:{rule.margin_right_cm} cm',
            f'T:{m_top} B:{m_bot} L:{m_left} R:{m_right} cm',
            'Page margins verified against rule.',
        )
    )
    actual_cols = _detect_docx_columns(sec)
    checks.append(
        _check_item(
            'Page Setup',
            'Column Layout',
            'pass' if actual_cols == rule.columns_count else 'fail',
            f'{rule.columns_count} column(s)',
            f'{actual_cols} column(s)',
            'Column count verified against rule.',
        )
    )
    has_pg = _has_docx_page_numbers(doc)
    checks.append(
        _check_item(
            'Page Setup',
            'Page Numbering',
            'pass' if (not rule.require_page_numbers or has_pg) else 'fail',
            'Page number field present',
            'Detected' if has_pg else 'Missing',
            'Page numbering verified.',
        )
    )

    paragraphs_text = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    headings_found = [p.text.strip() for p in doc.paragraphs if p.text.strip() and p.style and (p.style.name or '').lower().startswith('heading')]
    norm_headings = {_normalize_heading_label(h) for h in headings_found}
    for p_txt in paragraphs_text:
        if 2 <= len(p_txt) <= 65 and len(p_txt.split()) <= 6:
            norm_headings.add(_normalize_heading_label(p_txt))
    missing_sec = [
        req for req in (rule.required_sections or [])
        if _normalize_heading_label(req) not in norm_headings and not any(_normalize_heading_label(req) in h for h in norm_headings)
    ]
    checks.append(
        _check_item(
            'Structure',
            'Required Manuscript Sections',
            'pass' if not missing_sec else 'fail',
            ', '.join(rule.required_sections or []),
            'All present' if not missing_sec else f'Missing: {", ".join(missing_sec)}',
            'Required template section headings verified.',
        )
    )

    scored = _apply_severities_and_score(checks, rule)
    scored['checks'] = checks
    return scored


def run_template_verification(version: ManuscriptVersion) -> VerificationReport:
    """Execute Stage 1 automated verification on a ManuscriptVersion and persist a VerificationReport."""
    template: JournalAuthorTemplate | None = version.template_version or version.manuscript.template_version
    if template is None:
        template = version.manuscript.journal.active_author_template
    if template is None:
        raise ValueError('No active author template is configured for this journal.')

    rules = template.formatting_rules
    if version.file_format == ManuscriptVersion.FileFormat.PDF:
        checks, metadata, full_text, extracted_structure = _inspect_pdf(version, rules)
    else:
        checks, metadata, full_text, extracted_structure = _inspect_docx(version, rules)

    # Persist extracted text, structure, SHA-256, and security/hidden-text warnings on ManuscriptVersion
    sec_warnings = metadata.get('security_warnings') or []
    version.extracted_text = full_text[:150000]
    version.extracted_structure = extracted_structure
    version.hidden_text_flagged = bool(sec_warnings)
    version.security_warnings_json = sec_warnings
    if not version.file_sha256:
        version.file_sha256 = version.compute_sha256()
    version.save(
        update_fields=[
            'extracted_text',
            'extracted_structure',
            'file_sha256',
            'hidden_text_flagged',
            'security_warnings_json',
        ]
    )

    scored = _apply_severities_and_score(checks, rules)
    passed = scored['passed_count']
    warnings = scored['warning_count']
    failed = scored['failed_count']
    blocking_failed = scored['blocking_failed_count']
    not_verifiable = scored['not_verifiable_count']
    score = scored['compliance_score_pct']
    coverage = scored['check_coverage_pct']

    if blocking_failed > 0:
        overall = VerificationReport.OverallStatus.FAILED
        summary = (
            f'{blocking_failed} blocking check(s) failed ({failed} total fail, {warnings} warning(s), '
            f'{not_verifiable} not verifiable; {coverage}% check coverage). '
            'Review the itemized recommendations below and upload a corrected manuscript revision.'
        )
    elif failed > 0 or warnings > 0 or not_verifiable > 0:
        overall = VerificationReport.OverallStatus.WARNINGS
        summary = (
            f'All blocking formatting checks passed with {warnings} advisory warning(s) and '
            f'{not_verifiable} not-verifiable item(s) ({coverage}% check coverage). '
            'The manuscript is eligible for editorial assessment.'
        )
    else:
        overall = VerificationReport.OverallStatus.PASSED
        summary = f'All automated template formatting and structural checks passed ({coverage}% check coverage).'

    return VerificationReport.objects.create(
        manuscript_version=version,
        template_version=template,
        file_format_inspected=version.file_format,
        compliance_score_pct=Decimal(str(score)),
        check_coverage_pct=Decimal(str(coverage)),
        overall_status=overall,
        passed_count=passed,
        failed_count=failed,
        blocking_failed_count=blocking_failed,
        warning_count=warnings,
        not_verifiable_count=not_verifiable,
        checks_json=checks,
        extracted_metadata_json=metadata,
        summary_notes=summary,
    )


def build_verification_report_pdf_bytes(report: VerificationReport) -> bytes:
    """Generate a downloadable PDF Compliance Report for authors and editors."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=1.8 * cm,
        rightMargin=1.8 * cm,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        title=f'Verification Report - {report.manuscript_version}',
    )
    styles = getSampleStyleSheet()
    navy = colors.HexColor('#102D43')
    teal = colors.HexColor('#159A9C')
    h_title = ParagraphStyle('VRTitle', parent=styles['Title'], textColor=navy, fontSize=15, alignment=0)
    h_sub = ParagraphStyle('VRSub', parent=styles['Heading2'], textColor=teal, fontSize=10.5, spaceBefore=8, spaceAfter=4)
    body = ParagraphStyle('VRBody', parent=styles['Normal'], fontSize=8.8, leading=12.5, spaceAfter=5)
    cell_style = ParagraphStyle('VRCell', parent=styles['Normal'], fontSize=8, leading=10.5)

    ms = report.manuscript_version.manuscript
    story = [
        Paragraph('Automated Manuscript Template Verification Report', h_title),
        Paragraph(
            f'Manuscript: <b>{ms.manuscript_number}</b> (Version {report.manuscript_version.version_number}) | '
            f'Journal: <b>{escape(ms.journal.title)}</b> | '
            f'Template: <b>{escape(report.template_version.version_label) if report.template_version else "N/A"}</b>',
            body,
        ),
        Paragraph(
            f'<b>Compliance Score:</b> {report.compliance_score_pct}% ({report.get_overall_status_display()}) | '
            f'Passed: {report.passed_count} | Warnings: {report.warning_count} | Failed: {report.failed_count}',
            body,
        ),
        Paragraph(f'<i>Important Notice: {escape(report.disclaimer)}</i>', body),
        Spacer(1, 6),
        Paragraph('Itemized Formatting & Structural Checks', h_sub),
    ]

    rows = [['Check', 'Status', 'Expected', 'Observed & Recommendation']]
    for found in report.checks_json or []:
        # The checks quote the file of the author, so nothing in them is markup.
        item = {name: escape(str(value)) for name, value in found.items() if value is not None}
        rec = f'<br/><i>Action: {item["recommendation"]}</i>' if item.get('recommendation') else ''
        rows.append(
            [
                Paragraph(f'<b>{item.get("check_name", "")}</b><br/>{item.get("category", "")}', cell_style),
                Paragraph(item.get('status', '').upper(), cell_style),
                Paragraph(item.get('expected', ''), cell_style),
                Paragraph(f'{item.get("actual", "")}<br/>{item.get("message", "")}{rec}', cell_style),
            ]
        )

    tbl = Table(rows, colWidths=[3.6 * cm, 1.8 * cm, 4.2 * cm, 7.8 * cm], repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ('BACKGROUND', (0, 0), (-1, 0), navy),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 8.5),
                ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#CBD5E1')),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.HexColor('#F8FAFC'), colors.white]),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('LEFTPADDING', (0, 0), (-1, -1), 5),
                ('RIGHTPADDING', (0, 0), (-1, -1), 5),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(tbl)
    doc.build(story)
    return buf.getvalue()


def build_verification_report_pdf_bytes_cached(report: VerificationReport, ttl_seconds: int = 600) -> bytes:
    """Cache generated compliance report PDFs so repeat clicks do not re-run ReportLab."""
    from django.core.cache import cache

    cache_key = f'pub:vreport_pdf:{report.pk}:{int(report.created_at.timestamp())}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    pdf_bytes = build_verification_report_pdf_bytes(report)
    cache.set(cache_key, pdf_bytes, timeout=ttl_seconds)
    return pdf_bytes

