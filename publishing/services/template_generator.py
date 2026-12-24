"""
Author Manuscript Template Generator (Design #1).

Generates the unified official downloadable Microsoft Word (.docx) author submission template
and companion Author Guidelines PDF directly from the admin-configured TemplateFormattingRule.
Follows an IEEE-style self-documenting manuscript format explaining fonts, type sizes,
headings, figures, tables, citations, and mathematical equations (with real Office Math XML)
directly inside the manuscript body. Zero formatting rules are hardcoded.
"""

from __future__ import annotations

import io

from django.core.files.base import ContentFile
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from publishing.models import JournalAuthorTemplate, TemplateFormattingRule
from publishing.services.sample_figures import (
    generate_sample_figure_1_png,
    generate_sample_figure_2_png,
)


SECTION_INSTRUCTIONS = {
    'Abstract': (
        'Provide a concise, self-contained summary of your research background, methodology, key quantitative results, '
        'and main clinical or scientific conclusions. Do not include citations, displayed equations, or undefined '
        'abbreviations in the abstract.'
    ),
    'Keywords': (
        'List 4 to 6 comma-separated academic index terms in alphabetical order for repository discovery '
        '(e.g., Clinical AI, Continuous Glucose Monitoring, Diabetes Mellitus, Electrocardiography, Patient-Level Validation).'
    ),
    'Introduction': (
        'Introduce the clinical or engineering problem, scientific motivation, gaps in prior literature, and explicit '
        'study contributions. This unified Multition manuscript template is designed so authors across all Multition '
        'journals can focus on research content while maintaining consistent IEEE-style typography and layout [1], [2]. '
        'Do not modify page margins, paper dimensions, column count, or heading hierarchy when preparing your draft.'
    ),
    'Related Work': (
        'Critically review peer-reviewed prior studies relevant to your investigation and clearly state how your '
        'dataset, analytical method, or clinical validation advances the state of the art [3].'
    ),
    'Methodology': (
        'Describe study design, cohort eligibility, ethical safeguards, computational pipelines, mathematical '
        'formulations, and statistical validation procedures in sufficient detail for independent replication [4]. '
        'Replace the formatting reference subsections below with your own numbered methodology subsections before submission.'
    ),
    'Results': (
        'Report primary and secondary quantitative findings objectively with confidence intervals and subgroup '
        'analyses. Reference every table (e.g., Table 1, Table 2) and figure (e.g., Figure 1) explicitly in the narrative [5].'
    ),
    'Discussion': (
        'Interpret the clinical, physiological, or engineering significance of your results, compare with published '
        'benchmarks, and transparently discuss dataset limitations, bias risks, and generalizability.'
    ),
    'Conclusion': (
        'Summarize the principal scientific takeaways without repeating the abstract verbatim, and identify concrete '
        'clinical translation or future validation priorities.'
    ),
    'Acknowledgements': (
        'Acknowledge clinical collaborators, laboratories, biostatisticians, or technical staff who supported the work '
        'but do not meet full ICMJE authorship criteria.'
    ),
    'Funding Information': (
        'State all grant numbers, funding agencies, and institutional sponsors, or explicitly write: '
        '"This research received no specific grant from any funding agency."'
    ),
    'Conflict of Interest': (
        'Declare all financial, commercial, institutional, or personal relationships that could influence this work, '
        'or explicitly write: "The authors declare no competing interests."'
    ),
    'Data Availability': (
        'Specify where de-identified datasets, code repositories, model weights, or replication scripts can be accessed, '
        'including controlled-access governance or regulatory restrictions.'
    ),
    'Ethical Approval': (
        'Provide the Institutional Review Board (IRB) or Ethics Review Committee (ERC) protocol number, jurisdiction, '
        'and participant informed consent statement, or state the basis for ethical exemption.'
    ),
    'References': (
        'Format every bibliographic entry consistently according to the configured citation style and verify that every '
        'reference listed here is cited in the manuscript body.'
    ),
}


def _add_page_number_field(paragraph) -> None:
    """Insert a genuine Word PAGE field into a footer paragraph so automated inspection detects page numbering."""
    run = paragraph.add_run('Page ')
    run.font.size = Pt(9)
    fld_char_begin = OxmlElement('w:fldChar')
    fld_char_begin.set(qn('w:fldCharType'), 'begin')
    instr_text = OxmlElement('w:instrText')
    instr_text.set(qn('xml:space'), 'preserve')
    instr_text.text = ' PAGE '
    fld_char_sep = OxmlElement('w:fldChar')
    fld_char_sep.set(qn('w:fldCharType'), 'separate')
    fld_char_end = OxmlElement('w:fldChar')
    fld_char_end.set(qn('w:fldCharType'), 'end')

    r_pg = paragraph.add_run()
    r_pg.font.size = Pt(9)
    r_pg._r.append(fld_char_begin)
    r_pg._r.append(instr_text)
    r_pg._r.append(fld_char_sep)
    r_pg._r.append(fld_char_end)


def _set_section_columns(section, columns_count: int) -> None:
    sect_pr = section._sectPr
    cols = sect_pr.find(qn('w:cols'))
    if cols is None:
        cols = OxmlElement('w:cols')
        sect_pr.append(cols)
    cols.set(qn('w:num'), str(max(1, int(columns_count))))
    if columns_count > 1:
        cols.set(qn('w:space'), '420')


def _apply_run_font(run, font_name: str, size_pt: float, bold: bool = False, italic: bool = False, rgb=None):
    run.font.name = font_name
    run.font.size = Pt(float(size_pt))
    run.bold = bold
    run.italic = italic
    if rgb:
        run.font.color.rgb = RGBColor(*rgb)


def _sample_references_for_style(citation_style: str) -> list[str]:
    if citation_style == 'APA':
        return [
            'Ochieng, A., & Mutua, S. (2025). Reproducible clinical ECG validation across multi-site cohorts. Journal of Clinical AI, 14(2), 104-118.',
            'Wanjala, P., & Njeri, G. (2026). Longitudinal glycemic variability and Time-in-Range modeling in diabetes care. Multition Journal of Diabetes, Endocrinology & Metabolic Research, 1(1), 12-26.',
            'World Health Organization. (2024). Ethics and governance of artificial intelligence for health: Guidance on clinical validation. WHO Press.',
            'Kariuki, L., Wanjiku, E., & Patel, R. (2025). Patient-level data splitting for cardiometabolic deep learning. Digital Medicine, 8(4), 410-424.',
            'Nathan, D. M., Kuenen, J., Borg, R., Zheng, H., Schoenfeld, D., & Heine, R. J. (2008). Translating the A1C assay into estimated average glucose values. Diabetes Care, 31(8), 1473-1478.',
        ]
    if citation_style == 'Vancouver':
        return [
            '1. Ochieng A, Mutua S. Reproducible clinical ECG validation across multi-site cohorts. J Clin AI. 2025;14(2):104-118.',
            '2. Wanjala P, Njeri G. Longitudinal glycemic variability and Time-in-Range modeling in diabetes care. Multition J Diabetes Metab Res. 2026;1(1):12-26.',
            '3. World Health Organization. Ethics and governance of artificial intelligence for health. Geneva: WHO Press; 2024.',
            '4. Kariuki L, Wanjiku E, Patel R. Patient-level data splitting for cardiometabolic deep learning. Digit Med. 2025;8(4):410-424.',
            '5. Nathan DM, Kuenen J, Borg R, Zheng H, Schoenfeld D, Heine RJ. Translating the A1C assay into estimated average glucose values. Diabetes Care. 2008;31(8):1473-1478.',
        ]
    # IEEE / default numeric
    return [
        '[1] A. Ochieng and S. Mutua, "Reproducible clinical ECG validation across multi-site cohorts," Journal of Clinical AI, vol. 14, no. 2, pp. 104-118, 2025.',
        '[2] P. Wanjala and G. Njeri, "Longitudinal glycemic variability and Time-in-Range modeling in diabetes care," Multition J. Diabetes, Endocrinol. Metab. Res., vol. 1, no. 1, pp. 12-26, 2026.',
        '[3] World Health Organization, Ethics and Governance of Artificial Intelligence for Health. Geneva, Switzerland: WHO Press, 2024.',
        '[4] L. Kariuki, E. Wanjiku, and R. Patel, "Patient-level data splitting for cardiometabolic deep learning," Digital Medicine, vol. 8, no. 4, pp. 410-424, 2025.',
        '[5] D. M. Nathan et al., "Translating the A1C assay into estimated average glucose values," Diabetes Care, vol. 31, no. 8, pp. 1473-1478, 2008.',
    ]


def _omath_run(text: str, italic: bool = False, size_half_pt: int = 20) -> str:
    """Build an Office Math <m:r> element with Cambria Math and optional upright/italic styling."""
    style_xml = '' if italic else '<m:rPr><m:sty m:val="p"/></m:rPr>'
    return (
        f'<m:r>{style_xml}'
        f'<w:rPr><w:rFonts w:ascii="Cambria Math" w:hAnsi="Cambria Math"/>'
        f'<w:sz w:val="{size_half_pt}"/><w:szCs w:val="{size_half_pt}"/></w:rPr>'
        f'<m:t xml:space="preserve">{text}</m:t></m:r>'
    )


def _add_ieee_numbered_equation(
    doc: Document,
    omath_inner_xml: str,
    eq_number: int,
    primary_font: str,
    body_pt: float,
    printable_width_cm: float,
    line_spacing: float,
) -> None:
    """
    Insert a centered Microsoft Word Office Math (<m:oMath>) displayed equation with a
    flush-right parenthesized equation number (e.g., (1)) using IEEE-standard tab stops.
    """
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.line_spacing = line_spacing
    p.paragraph_format.tab_stops.add_tab_stop(Cm(printable_width_cm / 2.0), WD_TAB_ALIGNMENT.CENTER)
    p.paragraph_format.tab_stops.add_tab_stop(Cm(printable_width_cm), WD_TAB_ALIGNMENT.RIGHT)

    r_tab1 = p.add_run('\t')
    _apply_run_font(r_tab1, primary_font, body_pt)

    omath_xml = (
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'{omath_inner_xml}'
        '</m:oMath>'
    )
    p._p.append(parse_xml(omath_xml))

    r_num = p.add_run(f'\t({eq_number})')
    _apply_run_font(r_num, primary_font, body_pt)


def _build_equation_1_eag_xml(size_half_pt: int) -> str:
    """Equation (1): eAG = 28.7 x HbA_1c - 46.7 (Estimated Average Glucose from HbA1c)."""
    return (
        _omath_run('eAG', italic=False, size_half_pt=size_half_pt)
        + _omath_run(' = 28.7 \u00d7 ', italic=False, size_half_pt=size_half_pt)
        + '<m:sSub>'
        + f'<m:e>{_omath_run("HbA", italic=False, size_half_pt=size_half_pt)}</m:e>'
        + f'<m:sub>{_omath_run("1c", italic=False, size_half_pt=size_half_pt)}</m:sub>'
        + '</m:sSub>'
        + _omath_run(' \u2212 46.7', italic=False, size_half_pt=size_half_pt)
    )


def _build_equation_2_ece_xml(size_half_pt: int) -> str:
    """Equation (2): ECE = sum_{m=1}^{M} (|B_m| / N) |acc(B_m) - conf(B_m)|."""
    b_sub_m = (
        '<m:sSub>'
        + f'<m:e>{_omath_run("B", italic=True, size_half_pt=size_half_pt)}</m:e>'
        + f'<m:sub>{_omath_run("m", italic=True, size_half_pt=size_half_pt)}</m:sub>'
        + '</m:sSub>'
    )
    abs_bm = (
        _omath_run('|', italic=False, size_half_pt=size_half_pt)
        + b_sub_m
        + _omath_run('|', italic=False, size_half_pt=size_half_pt)
    )
    frac_bm_n = (
        '<m:f>'
        + f'<m:num>{abs_bm}</m:num>'
        + f'<m:den>{_omath_run("N", italic=True, size_half_pt=size_half_pt)}</m:den>'
        + '</m:f>'
    )
    nary_sum = (
        '<m:nary>'
        + '<m:naryPr><m:chr m:val="\u2211"/><m:limLoc m:val="undOvr"/></m:naryPr>'
        + f'<m:sub>{_omath_run("m", italic=True, size_half_pt=size_half_pt)}{_omath_run("=1", italic=False, size_half_pt=size_half_pt)}</m:sub>'
        + f'<m:sup>{_omath_run("M", italic=True, size_half_pt=size_half_pt)}</m:sup>'
        + f'<m:e>{frac_bm_n}</m:e>'
        + '</m:nary>'
    )
    return (
        _omath_run('ECE', italic=False, size_half_pt=size_half_pt)
        + _omath_run(' = ', italic=False, size_half_pt=size_half_pt)
        + nary_sum
        + _omath_run(' |acc(', italic=False, size_half_pt=size_half_pt)
        + b_sub_m
        + _omath_run(') \u2212 conf(', italic=False, size_half_pt=size_half_pt)
        + b_sub_m
        + _omath_run(')|', italic=False, size_half_pt=size_half_pt)
    )


def _style_table_cell_shading(cell, fill_hex: str = '102D43') -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _apply_academic_booktabs_style(table, border_hex: str = '102D43', rule_hex: str = 'CBD5E1') -> None:
    """
    Apply IEEE / Nature academic booktabs styling to a python-docx Table:
    thick top and bottom rules, crisp header bottom divider, subtle horizontal row hairlines,
    zero vertical gridlines, and generous academic cell padding.
    """
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="12" w:space="0" w:color="{border_hex}"/>'
        f'<w:bottom w:val="single" w:sz="12" w:space="0" w:color="{border_hex}"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{rule_hex}"/>'
        f'<w:left w:val="none"/>'
        f'<w:right w:val="none"/>'
        f'<w:insideV w:val="none"/>'
        f'</w:tblBorders>'
    )
    existing_borders = tbl_pr.find(qn('w:tblBorders'))
    if existing_borders is not None:
        tbl_pr.remove(existing_borders)
    tbl_pr.append(borders)

    cell_mar = parse_xml(
        f'<w:tblCellMar {nsdecls("w")}>'
        '<w:top w:w="80" w:type="dxa"/>'
        '<w:bottom w:w="80" w:type="dxa"/>'
        '<w:left w:w="110" w:type="dxa"/>'
        '<w:right w:w="110" w:type="dxa"/>'
        '</w:tblCellMar>'
    )
    existing_mar = tbl_pr.find(qn('w:tblCellMar'))
    if existing_mar is not None:
        tbl_pr.remove(existing_mar)
    tbl_pr.append(cell_mar)


def _add_embedded_sample_figure(
    doc: Document,
    png_bytes: bytes,
    width_cm: float,
    fig_label: str,
    caption_body: str,
    primary_font: str,
    body_pt: float,
    line_spacing: float,
) -> None:
    """Embed a crisp 300 DPI inline scientific figure centered with an official numbered caption below."""
    p_img = doc.add_paragraph()
    p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_img.paragraph_format.space_before = Pt(8)
    p_img.paragraph_format.space_after = Pt(4)
    p_img.paragraph_format.keep_with_next = True
    run_img = p_img.add_run()
    run_img.add_picture(io.BytesIO(png_bytes), width=Cm(width_cm))

    p_cap = doc.add_paragraph()
    p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_cap.paragraph_format.space_before = Pt(2)
    p_cap.paragraph_format.space_after = Pt(10)
    p_cap.paragraph_format.line_spacing = line_spacing
    r_lbl = p_cap.add_run(f'{fig_label} ')
    _apply_run_font(r_lbl, primary_font, body_pt, bold=True, rgb=(16, 45, 67))
    r_txt = p_cap.add_run(caption_body)
    _apply_run_font(r_txt, primary_font, body_pt, italic=True, rgb=(51, 65, 85))


def build_author_template_docx_bytes(template: JournalAuthorTemplate) -> bytes:
    """
    Build the editable Microsoft Word (.docx) unified author manuscript template matching
    TemplateFormattingRule, with IEEE-style self-documenting font explanations, a Type Sizes
    reference table, and numbered Office Math equations.
    """
    rules: TemplateFormattingRule = template.formatting_rules
    primary_font = (rules.allowed_fonts_list() or ['Times New Roman'])[0]
    body_pt = float(rules.body_font_size_pt)
    title_pt = float(rules.title_font_size_pt)
    h1_pt = float(rules.heading1_font_size_pt)
    h2_pt = float(rules.heading2_font_size_pt)
    line_spacing = float(rules.line_spacing)
    space_after = float(rules.paragraph_space_after_pt)
    size_half_pt = int(round(body_pt * 2))

    doc = Document()

    # Configure page dimensions and margins directly from admin-configured rules
    section = doc.sections[0]
    if rules.paper_size == TemplateFormattingRule.PaperSize.LETTER:
        page_w_cm, page_h_cm = 21.59, 27.94
    else:
        page_w_cm, page_h_cm = 21.0, 29.7
    section.page_width = Cm(page_w_cm)
    section.page_height = Cm(page_h_cm)

    section.top_margin = Cm(float(rules.margin_top_cm))
    section.bottom_margin = Cm(float(rules.margin_bottom_cm))
    section.left_margin = Cm(float(rules.margin_left_cm))
    section.right_margin = Cm(float(rules.margin_right_cm))
    _set_section_columns(section, rules.columns_count)

    printable_width_cm = max(
        8.0,
        (page_w_cm - float(rules.margin_left_cm) - float(rules.margin_right_cm)) / max(1, int(rules.columns_count)),
    )

    # Normal style defaults
    normal_style = doc.styles['Normal']
    normal_style.font.name = primary_font
    normal_style.font.size = Pt(body_pt)
    normal_style.paragraph_format.line_spacing = line_spacing
    normal_style.paragraph_format.space_after = Pt(space_after)

    # Header & Footer with genuine Word page number field
    header_p = section.header.paragraphs[0]
    header_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    h_run = header_p.add_run(f'{template.scope_title} | Author Manuscript Template ({template.version_label})')
    _apply_run_font(h_run, primary_font, 8.5, italic=True, rgb=(90, 107, 122))

    if rules.require_page_numbers:
        footer_p = section.footer.paragraphs[0]
        footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _add_page_number_field(footer_p)

    body_align = (
        WD_ALIGN_PARAGRAPH.JUSTIFY
        if rules.preferred_alignment == TemplateFormattingRule.AlignmentChoice.JUSTIFY
        else WD_ALIGN_PARAGRAPH.LEFT
    )

    # Paper Title
    p_title = doc.add_paragraph()
    p_title.style = doc.styles['Title']
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_after = Pt(8)
    r_title = p_title.add_run('[Paper Title: Replace With Your Concise, Informative Manuscript Title]')
    _apply_run_font(r_title, primary_font, title_pt, bold=True, rgb=(16, 45, 67))

    # Standardized Multi-Author and Affiliation Block
    p_auth_hdr = doc.add_paragraph()
    p_auth_hdr.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_auth_hdr.paragraph_format.space_after = Pt(4)
    r_auth1 = p_auth_hdr.add_run(
        'First Author Full Name*, Department / Faculty, Institution Name, City, Country, '
        'Email: author@institution.edu'
    )
    _apply_run_font(r_auth1, primary_font, body_pt, bold=True)

    p_auth2 = doc.add_paragraph()
    p_auth2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_auth2.paragraph_format.space_after = Pt(10)
    r_auth2 = p_auth2.add_run(
        'Second Author Full Name, Department / Faculty, Second Institution, City, Country, '
        'Email: coauthor@institution.edu  |  *Corresponding Author'
    )
    _apply_run_font(r_auth2, primary_font, body_pt, italic=True, rgb=(70, 88, 105))

    # Unified IEEE-Style Template Usage Banner
    p_box = doc.add_paragraph()
    p_box.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p_box.paragraph_format.space_after = Pt(10)
    p_box.paragraph_format.line_spacing = line_spacing
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="EEF5F9"/>')
    p_box._p.get_or_add_pPr().append(shading)
    r_box_lbl = p_box.add_run('UNIFIED AUTHOR TEMPLATE INSTRUCTIONS (REMOVE BEFORE FINAL SUBMISSION): ')
    _apply_run_font(r_box_lbl, primary_font, body_pt, bold=True, rgb=(16, 45, 67))
    r_box_txt = p_box.add_run(
        f'Scope: {template.scope_title} ({template.version_label}). '
        'This single standardized manuscript template is shared across all Multition Academic Journals '
        '(Cardiovascular & Metabolic AI, Diabetes, Endocrinology & Metabolic Research, and Biomedical Engineering & Clinical Informatics). '
        f'Paper: {rules.paper_size} ({page_w_cm:g} x {page_h_cm:g} cm), Margins: {rules.margin_top_cm} cm on all sides, '
        f'Font: {primary_font} {body_pt:g} pt body / {title_pt:g} pt title / {h1_pt:g} pt Heading 1 / {h2_pt:g} pt Heading 2, '
        f'Line Spacing: {line_spacing:g}, Citation Style: {rules.citation_style}. '
        'Just like IEEE manuscript templates, the Methodology and Results sections below explain exact font sizes, '
        'type styles, mathematical equation formatting, and figure/table rules. Do not design a custom journal cover; '
        'after acceptance, the Multition Publisher Engine applies the target journal official branding.'
    )
    _apply_run_font(r_box_txt, primary_font, body_pt)

    # Combine required + optional sections in logical order without duplicates, keeping References last
    ordered_sections: list[tuple[str, bool]] = []
    seen = set()
    for sec_name in (rules.required_sections or []):
        if sec_name not in seen:
            ordered_sections.append((sec_name, True))
            seen.add(sec_name)
    for sec_name in (rules.optional_sections or []):
        if sec_name not in seen:
            ordered_sections.append((sec_name, False))
            seen.add(sec_name)

    refs_entry = [s for s in ordered_sections if s[0].lower() == 'references']
    non_refs = [s for s in ordered_sections if s[0].lower() != 'references']
    ordered_sections = non_refs + refs_entry

    for sec_name, is_required in ordered_sections:
        p_h = doc.add_paragraph()
        p_h.style = doc.styles['Heading 1']
        p_h.paragraph_format.space_before = Pt(10)
        p_h.paragraph_format.space_after = Pt(4)
        p_h.paragraph_format.line_spacing = line_spacing
        r_h = p_h.add_run(sec_name)
        _apply_run_font(r_h, primary_font, h1_pt, bold=True, rgb=(16, 45, 67))

        if sec_name.lower() == 'references':
            p_ref_note = doc.add_paragraph()
            p_ref_note.alignment = body_align
            p_ref_note.paragraph_format.line_spacing = line_spacing
            p_ref_note.paragraph_format.space_after = Pt(space_after)
            r_rn = p_ref_note.add_run(
                f'Use {rules.citation_style} citation formatting consistently ({primary_font}, {body_pt:g} pt). '
                'Number citations consecutively in square brackets [1] in order of first appearance in the text; '
                'do not use "Ref. [3]" except at the beginning of a sentence. Replace the sample references below with your own:'
            )
            _apply_run_font(r_rn, primary_font, body_pt, italic=True)

            for ref_line in _sample_references_for_style(rules.citation_style):
                p_ref = doc.add_paragraph()
                p_ref.alignment = body_align
                p_ref.paragraph_format.line_spacing = line_spacing
                p_ref.paragraph_format.space_after = Pt(space_after)
                r_ref = p_ref.add_run(ref_line)
                _apply_run_font(r_ref, primary_font, body_pt)
            continue

        instruction = SECTION_INSTRUCTIONS.get(
            sec_name,
            f'Enter content for the {sec_name} section following the unified formatting rules.',
        )
        tag = 'Required Section' if is_required else 'Optional / As Applicable'
        p_body = doc.add_paragraph()
        p_body.alignment = body_align
        p_body.paragraph_format.line_spacing = line_spacing
        p_body.paragraph_format.space_after = Pt(space_after)
        r_body = p_body.add_run(f'[{tag}] {instruction}')
        _apply_run_font(r_body, primary_font, body_pt)

        # IEEE-Style In-Manuscript Fonts, Type Sizes & Equations Specification inside Methodology
        if sec_name.lower() == 'methodology':
            # Subsection A: Fonts and Type Sizes (IEEE-Style)
            p_sub_a = doc.add_paragraph()
            p_sub_a.style = doc.styles['Heading 2']
            p_sub_a.paragraph_format.space_before = Pt(8)
            p_sub_a.paragraph_format.space_after = Pt(3)
            r_sub_a = p_sub_a.add_run('A. Fonts, Type Sizes, and Paragraph Styling (IEEE-Style Guide)')
            _apply_run_font(r_sub_a, primary_font, h2_pt, bold=True, rgb=(21, 154, 156))

            p_font_explain = doc.add_paragraph()
            p_font_explain.alignment = body_align
            p_font_explain.paragraph_format.line_spacing = line_spacing
            p_font_explain.paragraph_format.space_after = Pt(space_after)
            r_fe = p_font_explain.add_run(
                f'Use {primary_font} throughout the entire manuscript (allowed families: {rules.allowed_font_families}). '
                f'Set body text to {body_pt:g} pt regular, paper title to {title_pt:g} pt bold centered, primary section '
                f'headings (Heading 1) to {h1_pt:g} pt bold, and secondary subheadings (Heading 2) to {h2_pt:g} pt bold. '
                f'Maintain {line_spacing:g} line spacing, {space_after:g} pt spacing after paragraphs, and '
                f'{rules.get_preferred_alignment_display().lower()} body alignment. Embed all fonts when exporting to PDF '
                'and never substitute decorative or sans-serif body fonts. Table 1 summarizes all manuscript type sizes '
                'and visual styles checked by the automated verification engine [1].'
            )
            _apply_run_font(r_fe, primary_font, body_pt)

            # Table 1: Classic IEEE-style Type Sizes & Styles Reference Table
            p_tcap1 = doc.add_paragraph()
            p_tcap1.alignment = WD_ALIGN_PARAGRAPH.LEFT
            p_tcap1.paragraph_format.space_before = Pt(6)
            p_tcap1.paragraph_format.space_after = Pt(3)
            r_tcap1 = p_tcap1.add_run(
                'Table 1. Summary of Manuscript Type Sizes, Font Styles, and Alignment (IEEE-Style Specification).'
            )
            _apply_run_font(r_tcap1, primary_font, body_pt, bold=True)

            type_rows = [
                ['Manuscript Element', 'Font Family', 'Size (pt)', 'Style & Alignment'],
                ['Paper Title', primary_font, f'{title_pt:g} pt', 'Bold, Centered, Title Case'],
                ['Author Names & Primary Affiliation', primary_font, f'{body_pt:g} pt', 'Bold (first author) / Regular, Centered'],
                ['Co-Author Affiliations & Emails', primary_font, f'{body_pt:g} pt', 'Italic, Centered, mark *Corresponding Author'],
                ['Abstract & Keywords Text', primary_font, f'{body_pt:g} pt', f'Regular, {rules.get_preferred_alignment_display()} ({rules.min_abstract_words}-{rules.max_abstract_words} words)'],
                ['Section Headings (Heading 1)', primary_font, f'{h1_pt:g} pt', 'Bold, Left-aligned, Word Heading 1 style'],
                ['Subheadings (Heading 2)', primary_font, f'{h2_pt:g} pt', 'Bold or Italic, Left-aligned, Word Heading 2 style'],
                ['Main Body Text', primary_font, f'{body_pt:g} pt', f'Regular, {rules.get_preferred_alignment_display()}, {line_spacing:g} line spacing'],
                ['Displayed Equations & Numbers', 'Cambria Math / ' + primary_font, f'{body_pt:g} pt', 'Centered equation; flush-right number (1), (2)'],
                ['Table Captions (Above Table)', primary_font, f'{body_pt:g} pt', 'Bold, Left-aligned (e.g., Table 1. Caption)'],
                ['Figure Captions (Below Figure)', primary_font, f'{body_pt:g} pt', 'Italic or Regular, Centered (e.g., Figure 1. Caption)'],
                ['Page Numbers & Running Header', primary_font, '8.5-9 pt', 'Footer centered PAGE field; header right-aligned italic'],
                ['References List', primary_font, f'{body_pt:g} pt', f'Regular, {rules.citation_style} format (min {rules.min_references_count} refs)'],
            ]
            tbl1 = doc.add_table(rows=len(type_rows), cols=4)
            _apply_academic_booktabs_style(tbl1)
            for r_idx, row_vals in enumerate(type_rows):
                for c_idx, text in enumerate(row_vals):
                    cell = tbl1.rows[r_idx].cells[c_idx]
                    cell_p = cell.paragraphs[0]
                    cell_p.paragraph_format.space_after = Pt(2)
                    cell_p.paragraph_format.line_spacing = line_spacing
                    if r_idx == 0:
                        _style_table_cell_shading(cell, '102D43')
                        r_c = cell_p.add_run(text)
                        _apply_run_font(r_c, primary_font, body_pt, bold=True, rgb=(255, 255, 255))
                    else:
                        if r_idx % 2 == 0:
                            _style_table_cell_shading(cell, 'F6F9FC')
                        r_c = cell_p.add_run(text)
                        _apply_run_font(r_c, primary_font, body_pt, bold=(c_idx == 0))

            p_tnote1 = doc.add_paragraph()
            p_tnote1.alignment = WD_ALIGN_PARAGRAPH.LEFT
            p_tnote1.paragraph_format.space_before = Pt(3)
            p_tnote1.paragraph_format.space_after = Pt(6)
            r_tn1 = p_tnote1.add_run(
                'Note: Table captions are always placed ABOVE the table; explanatory footnotes and abbreviations are placed directly BELOW the table.'
            )
            _apply_run_font(r_tn1, primary_font, body_pt, italic=True, rgb=(71, 85, 105))

            # Subsection B: Mathematical Equations (IEEE-Style with real Office Math XML)
            p_sub_b = doc.add_paragraph()
            p_sub_b.style = doc.styles['Heading 2']
            p_sub_b.paragraph_format.space_before = Pt(10)
            p_sub_b.paragraph_format.space_after = Pt(3)
            r_sub_b = p_sub_b.add_run('B. Mathematical Equations and Notation')
            _apply_run_font(r_sub_b, primary_font, h2_pt, bold=True, rgb=(21, 154, 156))

            p_eq_rules1 = doc.add_paragraph()
            p_eq_rules1.alignment = body_align
            p_eq_rules1.paragraph_format.line_spacing = line_spacing
            p_eq_rules1.paragraph_format.space_after = Pt(space_after)
            r_eq1 = p_eq_rules1.add_run(
                'Format all mathematical equations using the native Microsoft Word Equation Editor (Insert -> Equation, '
                'Cambria Math). Never insert screenshots, bitmaps, or uneditable images of equations. Use italic type '
                'for scalar variables (e.g., x, y, m, N), bold upright type for vectors and matrices (e.g., w, X), and '
                'upright Roman type for standard functions (sin, cos, exp, log, acc, conf), clinical units (mg/dL, mmol/L, '
                'ms, Hz), and descriptive text subscripts (HbA1c, TIR, ECE). Always use a proper Unicode minus sign '
                '(\u2212) rather than a keyboard hyphen (-). Center displayed equations and place consecutive parenthesized '
                'numbers flush against the right margin using tab stops, as demonstrated in (1) and (2).'
            )
            _apply_run_font(r_eq1, primary_font, body_pt)

            p_eq_lead1 = doc.add_paragraph()
            p_eq_lead1.alignment = body_align
            p_eq_lead1.paragraph_format.line_spacing = line_spacing
            p_eq_lead1.paragraph_format.space_after = Pt(3)
            r_el1 = p_eq_lead1.add_run(
                'For glycemic metabolism studies, estimated average glucose (eAG) relates to glycated hemoglobin as shown in (1) [5]:'
            )
            _apply_run_font(r_el1, primary_font, body_pt)

            _add_ieee_numbered_equation(
                doc=doc,
                omath_inner_xml=_build_equation_1_eag_xml(size_half_pt),
                eq_number=1,
                primary_font=primary_font,
                body_pt=body_pt,
                printable_width_cm=printable_width_cm,
                line_spacing=line_spacing,
            )

            p_eq_def1 = doc.add_paragraph()
            p_eq_def1.alignment = body_align
            p_eq_def1.paragraph_format.line_spacing = line_spacing
            p_eq_def1.paragraph_format.space_after = Pt(space_after)
            r_ed1 = p_eq_def1.add_run(
                'where eAG is the estimated average blood glucose expressed in mg/dL (divide by 18.018 to convert to mmol/L) '
                'and HbA1c is the glycated hemoglobin percentage (%). Punctuate equations with a comma or period when '
                'they form part of a sentence, and define every symbol immediately after the equation.'
            )
            _apply_run_font(r_ed1, primary_font, body_pt)

            p_eq_lead2 = doc.add_paragraph()
            p_eq_lead2.alignment = body_align
            p_eq_lead2.paragraph_format.line_spacing = line_spacing
            p_eq_lead2.paragraph_format.space_after = Pt(3)
            r_el2 = p_eq_lead2.add_run(
                'Equation (2) illustrates summation and fraction notation for Expected Calibration Error (ECE) in clinical AI validation [4]:'
            )
            _apply_run_font(r_el2, primary_font, body_pt)

            _add_ieee_numbered_equation(
                doc=doc,
                omath_inner_xml=_build_equation_2_ece_xml(size_half_pt),
                eq_number=2,
                primary_font=primary_font,
                body_pt=body_pt,
                printable_width_cm=printable_width_cm,
                line_spacing=line_spacing,
            )

            p_eq_def2 = doc.add_paragraph()
            p_eq_def2.alignment = body_align
            p_eq_def2.paragraph_format.line_spacing = line_spacing
            p_eq_def2.paragraph_format.space_after = Pt(space_after)
            r_ed2 = p_eq_def2.add_run(
                'where M is the number of confidence bins, |B_m| is the number of patient predictions in bin m, N is the '
                'total evaluation sample size, and acc(B_m) and conf(B_m) denote empirical accuracy and mean predicted '
                'probability in bin m, respectively. Refer to equations simply as "(1)" or "(2)" mid-sentence; write '
                '"Equation (2)" only at the beginning of a sentence.'
            )
            _apply_run_font(r_ed2, primary_font, body_pt)

            # Subsection C: Units, Abbreviations & Study Design
            p_sub_c = doc.add_paragraph()
            p_sub_c.style = doc.styles['Heading 2']
            p_sub_c.paragraph_format.space_before = Pt(8)
            p_sub_c.paragraph_format.space_after = Pt(3)
            r_sub_c = p_sub_c.add_run('C. Units, Abbreviations, and Reproducible Study Design')
            _apply_run_font(r_sub_c, primary_font, h2_pt, bold=True, rgb=(21, 154, 156))

            p_sub_c_body = doc.add_paragraph()
            p_sub_c_body.alignment = body_align
            p_sub_c_body.paragraph_format.line_spacing = line_spacing
            p_sub_c_body.paragraph_format.space_after = Pt(space_after)
            citation_hint = '[1], [2]' if rules.citation_style == 'IEEE' else '(Ochieng & Mutua, 2025)'
            r_scb = p_sub_c_body.add_run(
                'Use SI units as primary units (e.g., mmol/L for blood glucose, with conventional mg/dL in parentheses '
                'where clinically helpful). Define every abbreviation the first time it appears in the body text, even '
                'after defining it in the abstract. Document patient-level data splitting, preprocessing, statistical '
                f'tests, and subgroup fairness audits with clear in-text citations {citation_hint}.'
            )
            _apply_run_font(r_scb, primary_font, body_pt)

            # Subsection D: Figures, Tables & Captions Guide
            p_sub_d = doc.add_paragraph()
            p_sub_d.style = doc.styles['Heading 2']
            p_sub_d.paragraph_format.space_before = Pt(8)
            p_sub_d.paragraph_format.space_after = Pt(3)
            r_sub_d = p_sub_d.add_run('D. Figures, Tables, and Caption Formatting Rules')
            _apply_run_font(r_sub_d, primary_font, h2_pt, bold=True, rgb=(21, 154, 156))

            p_sub_d_body = doc.add_paragraph()
            p_sub_d_body.alignment = body_align
            p_sub_d_body.paragraph_format.line_spacing = line_spacing
            p_sub_d_body.paragraph_format.space_after = Pt(space_after)
            r_sdb = p_sub_d_body.add_run(
                f'Embed all figures inline (never inside floating text boxes) at a minimum resolution of {max(300, int(rules.min_image_dpi))} DPI '
                f'(automated minimum threshold: {rules.min_image_dpi} DPI, {rules.min_image_width_px} px width). '
                'Place numbered figure captions directly BELOW each figure (e.g., "Figure 1. Caption text.") centered beneath the artwork. '
                'Place numbered table captions directly ABOVE each table (e.g., "Table 2. Caption text."), use clean horizontal booktabs rules '
                'without vertical borders, align numeric columns consistently, and place table footnotes immediately below the bottom rule. '
                'The Results section below includes a publication-grade sample table (Table 2) and two 300 DPI sample figures (Figure 1 and Figure 2) '
                'that demonstrate exact styling and are automatically typeset into the final branded journal PDF upon acceptance.'
            )
            _apply_run_font(r_sdb, primary_font, body_pt)

        if sec_name.lower() == 'results':
            # Sample Table 2: Publication-Grade 5-Column Biomedical Results Table (Booktabs + Footnote)
            p_tcap2 = doc.add_paragraph()
            p_tcap2.alignment = WD_ALIGN_PARAGRAPH.LEFT
            p_tcap2.paragraph_format.space_before = Pt(6)
            p_tcap2.paragraph_format.space_after = Pt(3)
            p_tcap2.paragraph_format.keep_with_next = True
            r_tcap2_lbl = p_tcap2.add_run('Table 2. ')
            _apply_run_font(r_tcap2_lbl, primary_font, body_pt, bold=True, rgb=(16, 45, 67))
            r_tcap2_txt = p_tcap2.add_run(
                'Primary Discrimination, Calibration, and Clinical Sensitivity Metrics Across Subject-Disjoint Validation Cohorts '
                '(Replace With Your Study Results; Always Keep Table Captions Above the Table).'
            )
            _apply_run_font(r_tcap2_txt, primary_font, body_pt, bold=True, rgb=(30, 41, 59))

            headers2 = [
                'Cohort / Model Architecture',
                'Subjects (n)',
                'AUROC (95% CI)',
                'ECE',
                'Sens. / Spec. (%)',
                'p-value',
            ]
            rows_data2 = [
                ['Internal Patient-Level Split (Multition Net)', '1,420', '0.914 (0.892-0.935)', '0.031', '88.6 / 86.2', '<0.001'],
                ['External Hospital Cohort A (Nairobi)', '618', '0.887 (0.861-0.912)', '0.038', '85.1 / 84.0', '<0.001'],
                ['External CGM Diabetes Cohort B', '412', '0.896 (0.868-0.921)', '0.034', '86.4 / 85.3', '<0.001'],
                ['Demographic Subgroup Audit (Age >= 65)', '389', '0.881 (0.849-0.909)', '0.041', '84.3 / 83.1', '0.002'],
                ['Baseline Regularized Logistic Regression', '1,420', '0.792 (0.764-0.819)', '0.079', '74.5 / 72.8', 'Ref.'],
            ]
            tbl2 = doc.add_table(rows=1 + len(rows_data2), cols=len(headers2))
            _apply_academic_booktabs_style(tbl2)
            for c_idx, text in enumerate(headers2):
                cell = tbl2.rows[0].cells[c_idx]
                _style_table_cell_shading(cell, '102D43')
                cell_p = cell.paragraphs[0]
                cell_p.alignment = WD_ALIGN_PARAGRAPH.LEFT if c_idx == 0 else WD_ALIGN_PARAGRAPH.CENTER
                cell_p.paragraph_format.space_after = Pt(2)
                r_c = cell_p.add_run(text)
                _apply_run_font(r_c, primary_font, body_pt, bold=True, rgb=(255, 255, 255))
            for r_idx, row_vals in enumerate(rows_data2, start=1):
                for c_idx, text in enumerate(row_vals):
                    cell = tbl2.rows[r_idx].cells[c_idx]
                    if r_idx % 2 == 0:
                        _style_table_cell_shading(cell, 'F6F9FC')
                    cell_p = cell.paragraphs[0]
                    cell_p.alignment = WD_ALIGN_PARAGRAPH.LEFT if c_idx == 0 else WD_ALIGN_PARAGRAPH.CENTER
                    cell_p.paragraph_format.space_after = Pt(2)
                    r_c = cell_p.add_run(text)
                    _apply_run_font(r_c, primary_font, body_pt, bold=(r_idx == 1 and c_idx in {0, 2}))

            p_tnote2 = doc.add_paragraph()
            p_tnote2.alignment = WD_ALIGN_PARAGRAPH.LEFT
            p_tnote2.paragraph_format.space_before = Pt(3)
            p_tnote2.paragraph_format.space_after = Pt(8)
            r_tn2 = p_tnote2.add_run(
                'Abbreviations: AUROC, Area Under the Receiver Operating Characteristic Curve; CGM, Continuous Glucose Monitoring; '
                'CI, Confidence Interval; ECE, Expected Calibration Error; Ref., Reference comparator (DeLong test p-value).'
            )
            _apply_run_font(r_tn2, primary_font, body_pt, italic=True, rgb=(71, 85, 105))

            # Sample Figure 1: Embedded 300 DPI ROC & Calibration Two-Panel Chart + Caption Below
            fig_width_cm = min(14.8, max(10.0, printable_width_cm - 0.6))
            _add_embedded_sample_figure(
                doc=doc,
                png_bytes=generate_sample_figure_1_png(),
                width_cm=fig_width_cm,
                fig_label='Figure 1.',
                caption_body=(
                    'Discrimination and probability calibration validation across internal subject-level and external clinical cohorts. '
                    '(a) Receiver operating characteristic (ROC) curves comparing the primary architecture (AUROC = 0.914, shaded 95% CI) '
                    'against external validation (AUROC = 0.887) and logistic baseline (AUROC = 0.792). '
                    '(b) Ten-bin reliability diagram demonstrating tight calibration (ECE = 0.031, Brier = 0.084). '
                    f'[Sample 300 DPI figure: replace with your study figure >= {rules.min_image_dpi} DPI and retain the caption below.]'
                ),
                primary_font=primary_font,
                body_pt=body_pt,
                line_spacing=line_spacing,
            )

            # Sample Figure 2: Embedded 300 DPI 24-Hour CGM Profile + Caption Below
            _add_embedded_sample_figure(
                doc=doc,
                png_bytes=generate_sample_figure_2_png(),
                width_cm=fig_width_cm,
                fig_label='Figure 2.',
                caption_body=(
                    'Representative 24-hour ambulatory continuous glucose monitoring (CGM) glycemic profile (n = 412 patients) '
                    'showing cohort mean trajectory with interquartile ribbon (IQR), meal markers, shaded target Time-in-Range '
                    '(3.9-10.0 mmol/L; TIR = 78.4%), and dual SI (mmol/L) and conventional (mg/dL) Y-axis scaling. '
                    '[Sample 300 DPI figure demonstrating SI + conventional axis labeling; replace before final submission.]'
                ),
                primary_font=primary_font,
                body_pt=body_pt,
                line_spacing=line_spacing,
            )

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def build_author_guidelines_pdf_bytes(template: JournalAuthorTemplate) -> bytes:
    """Build the downloadable PDF Unified Author Formatting, Typography & Equations Guidelines reference sheet."""
    rules: TemplateFormattingRule = template.formatting_rules
    primary_font = (rules.allowed_fonts_list() or ['Times New Roman'])[0]
    page_size = LETTER if rules.paper_size == TemplateFormattingRule.PaperSize.LETTER else A4
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=page_size,
        leftMargin=2.0 * cm,
        rightMargin=2.0 * cm,
        topMargin=2.0 * cm,
        bottomMargin=2.0 * cm,
        title=f'{template.scope_title} Author Guidelines ({template.version_label})',
    )
    styles = getSampleStyleSheet()
    navy = colors.HexColor('#102D43')
    teal = colors.HexColor('#159A9C')

    h_title = ParagraphStyle('GuideTitle', parent=styles['Title'], textColor=navy, fontSize=15.5, leading=20, alignment=0)
    h_sub = ParagraphStyle('GuideSub', parent=styles['Heading2'], textColor=teal, fontSize=11, spaceBefore=10, spaceAfter=4)
    body = ParagraphStyle('GuideBody', parent=styles['Normal'], fontSize=9.2, leading=13.5, spaceAfter=5)

    story = [
        Paragraph(f'{template.scope_title}', h_title),
        Paragraph(f'Official Unified Author Manuscript Guidelines (IEEE-Style Typography & Equations) | {template.version_label}', h_sub),
        Paragraph(
            'One unified Microsoft Word (.docx) Author Template applies across all Multition Academic Journals '
            '(Cardiovascular & Metabolic AI, Diabetes, Endocrinology & Metabolic Research, and Biomedical Engineering & Clinical Informatics). '
            'The automated verification engine inspects submitted manuscripts against the exact rules below. '
            'Do not create a custom journal masthead; approved manuscripts are professionally typeset by the '
            'Multition Publisher Engine into each journal official branded layout after editorial acceptance.',
            body,
        ),
        Spacer(1, 5),
    ]

    spec_rows = [
        ['Formatting Rule', 'Unified Required Specification'],
        ['Paper Dimensions', rules.get_paper_size_display()],
        [
            'Page Margins (Top / Bottom / Left / Right)',
            f'{rules.margin_top_cm} / {rules.margin_bottom_cm} / {rules.margin_left_cm} / {rules.margin_right_cm} cm (+/- {rules.margin_tolerance_cm} cm)',
        ],
        ['Allowed Font Families', rules.allowed_font_families],
        ['Body Text Size & Style', f'{primary_font}, {rules.body_font_size_pt} pt Regular (+/- {rules.body_font_tolerance_pt} pt)'],
        ['Paper Title / Heading 1 / Heading 2', f'{rules.title_font_size_pt} pt Bold / {rules.heading1_font_size_pt} pt Bold / {rules.heading2_font_size_pt} pt Bold'],
        ['Line Spacing & Space After', f'{rules.line_spacing} (+/- {rules.line_spacing_tolerance}), {rules.paragraph_space_after_pt} pt space after'],
        ['Columns & Alignment', f'{rules.columns_count} column(s), {rules.get_preferred_alignment_display()}'],
        ['Page Numbering', 'Required Word PAGE field in footer' if rules.require_page_numbers else 'Optional'],
        ['Images & Tables', f'Min {rules.min_image_dpi} DPI ({rules.min_image_width_px}px width); Table captions above, Figure captions below'],
        ['Mathematical Equations', 'Word Equation Editor (Cambria Math); centered equations; flush-right numbers (1), (2)'],
        ['Reference Style & Minimum Count', f'{rules.citation_style} style; minimum {rules.min_references_count} references with in-text citations'],
        ['Abstract & Keywords', f'{rules.min_abstract_words} to {rules.max_abstract_words} words; at least {rules.min_keywords_count} keywords'],
        ['Peer Review Governance', template.review_model_summary],
    ]
    tbl = Table(spec_rows, colWidths=[6.2 * cm, 10.6 * cm])
    tbl.setStyle(
        TableStyle(
            [
                ('BACKGROUND', (0, 0), (-1, 0), navy),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 8.6),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.HexColor('#F7FAFC'), colors.white]),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('LEFTPADDING', (0, 0), (-1, -1), 6),
                ('RIGHTPADDING', (0, 0), (-1, -1), 6),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(tbl)
    story.append(Spacer(1, 8))

    story.append(Paragraph('IEEE-Style Mathematical Equation Rules', h_sub))
    story.append(
        Paragraph(
            '1. Author all equations with Microsoft Word native Equation Editor (Insert -> Equation, Cambria Math); never paste raster images of equations.<br/>'
            '2. Use italic for scalar variables (x, m, N), bold upright for vectors/matrices (w, X), and upright Roman for functions (sin, exp, log, acc), units (mg/dL, mmol/L), and descriptive subscripts (HbA1c, ECE).<br/>'
            '3. Center displayed equations and align consecutive parenthesized equation numbers (1), (2) flush against the right margin.<br/>'
            '4. Refer to equations as "(1)" mid-sentence and "Equation (1)" only at the start of a sentence. Define every symbol immediately after the equation.',
            body,
        )
    )

    story.append(Paragraph('Required Manuscript Sections', h_sub))
    story.append(Paragraph(', '.join(rules.required_sections or []), body))

    story.append(Paragraph('Standardized Author Information Structure', h_sub))
    story.append(
        Paragraph(
            'Every author must include full name, department/faculty (where applicable), institutional affiliation, '
            'city, country, and email address, clearly marking the corresponding author. Example: '
            '<i>Jane A. Mwangi, Department of Biomedical Engineering, Example University, Nairobi, Kenya, '
            'Email: j.mwangi@example.edu</i>.',
            body,
        )
    )
    story.append(Paragraph('AI Use Disclosure & Research Integrity', h_sub))
    story.append(Paragraph(template.ai_policy_summary, body))

    doc.build(story)
    return buf.getvalue()


def generate_and_attach_template_files(template: JournalAuthorTemplate, overwrite: bool = False) -> None:
    """Ensure a JournalAuthorTemplate has downloadable DOCX and PDF guideline files attached."""
    if not hasattr(template, 'formatting_rules'):
        TemplateFormattingRule.objects.create(template=template)
    safe_code = template.scope_code.lower().replace('-', '_')
    safe_ver = template.version_label.lower().replace('.', '_').replace(' ', '_')

    if overwrite or not template.docx_file:
        docx_bytes = build_author_template_docx_bytes(template)
        template.docx_file.save(f'{safe_code}_author_template_{safe_ver}.docx', ContentFile(docx_bytes), save=False)

    if overwrite or not template.guidelines_pdf_file:
        pdf_bytes = build_author_guidelines_pdf_bytes(template)
        template.guidelines_pdf_file.save(f'{safe_code}_author_guidelines_{safe_ver}.pdf', ContentFile(pdf_bytes), save=False)

    template.save(update_fields=['docx_file', 'guidelines_pdf_file', 'updated_at'])
