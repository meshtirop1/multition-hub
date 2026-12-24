"""Idempotent seed command for Multition Academic Publishing journals, templates, branding, and sample publication."""

import io
from decimal import Decimal

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.utils import timezone
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt, RGBColor

from accounts.models import User
from divisions.models import Division
from publishing.department_journals import open_department_journals
from publishing.models import (
    AuthorProfile,
    EditorialDecisionRecord,
    ExternalProviderConfig,
    Journal,
    JournalAuthorTemplate,
    Manuscript,
    ManuscriptAuthor,
    ManuscriptVersion,
    PublicationRecord,
    PublisherBrandTemplate,
    TemplateFormattingRule,
)
from publishing.services.publisher_engine import finalize_official_publication_pdf
from publishing.services.sample_figures import (
    generate_sample_figure_1_png,
    generate_sample_figure_2_png,
)
from publishing.services.template_generator import (
    _add_embedded_sample_figure,
    _add_ieee_numbered_equation,
    _add_page_number_field,
    _apply_academic_booktabs_style,
    _apply_run_font,
    _build_equation_1_eag_xml,
    _build_equation_2_ece_xml,
    _set_section_columns,
    _style_table_cell_shading,
    generate_and_attach_template_files,
)
from publishing.services.verification_engine import run_template_verification


SEEDED_ARTICLE_TITLE = (
    'Subject-Level Cross-Validation Standards for Longitudinal Electrocardiography and Glycemic Signal Modeling'
)
SEEDED_ARTICLE_ABSTRACT = (
    'Background: Unverified clinical machine learning evaluations that partition individual physiological recordings '
    'rather than unique human subjects introduce severe optimistic bias in cardiovascular and metabolic health research. '
    'Methods: We specify an auditable subject-level validation architecture integrating 12-lead electrocardiography '
    '(ECG) morphology embeddings with 14-day ambulatory continuous glucose monitoring (CGM) glycemic variability profiles '
    'across five-fold patient-disjoint cohorts (n = 618 subjects, 1,940 recordings; 412 patients in the longitudinal '
    'CGM subcohort). Probability calibration was audited using 10-bin Expected Calibration Error (ECE) alongside '
    'demographic subgroup parity checks and estimated average glucose translation. Results: Patient-disjoint validation '
    'yielded an internal AUROC of 0.914 (95% CI: 0.892-0.934; external site AUROC 0.887) with an ECE of 0.031 and '
    'Brier score of 0.084, whereas naive record-level splitting inflated apparent AUROC to 0.961 while degrading '
    'calibration error to 0.068 (p < 0.001). Conclusion: Enforcing patient-disjoint partitioning, calibration auditing, '
    'and dual-unit CGM profiling eliminates data leakage and establishes reproducible hospital clinical AI evidence.'
)


def _build_seeded_published_article_docx_bytes(template: JournalAuthorTemplate) -> bytes:
    """
    Build a genuine, complete, publication-ready scientific manuscript DOCX for the flagship
    seeded publication e20260001 (zero template placeholders, real prose, Office Math equations,
    academic booktabs tables, and embedded 300 DPI scientific figures with captions).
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
    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(float(rules.margin_top_cm))
    section.bottom_margin = Cm(float(rules.margin_bottom_cm))
    section.left_margin = Cm(float(rules.margin_left_cm))
    section.right_margin = Cm(float(rules.margin_right_cm))
    _set_section_columns(section, rules.columns_count)
    printable_w = max(10.0, 21.0 - float(rules.margin_left_cm) - float(rules.margin_right_cm))

    normal_style = doc.styles['Normal']
    normal_style.font.name = primary_font
    normal_style.font.size = Pt(body_pt)
    normal_style.paragraph_format.line_spacing = line_spacing
    normal_style.paragraph_format.space_after = Pt(space_after)

    for lvl, sz in ((1, h1_pt), (2, h2_pt)):
        h_style = doc.styles[f'Heading {lvl}']
        h_style.font.name = primary_font
        h_style.font.size = Pt(sz)
        h_style.font.bold = True
        h_style.font.color.rgb = RGBColor(16, 45, 67)

    footer_p = section.footer.paragraphs[0]
    footer_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _add_page_number_field(footer_p)

    def _add_body(text: str):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.line_spacing = line_spacing
        p.paragraph_format.space_after = Pt(space_after)
        r = p.add_run(text)
        _apply_run_font(r, primary_font, body_pt)
        return p

    def _add_h1(text: str):
        p = doc.add_heading(level=1)
        p.paragraph_format.space_before = Pt(12)
        p.paragraph_format.space_after = Pt(4)
        r = p.add_run(text)
        _apply_run_font(r, primary_font, h1_pt, bold=True, rgb=(16, 45, 67))
        return p

    def _add_h2(text: str):
        p = doc.add_heading(level=2)
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.space_after = Pt(3)
        r = p.add_run(text)
        _apply_run_font(r, primary_font, h2_pt, bold=True, italic=True, rgb=(21, 154, 156))
        return p

    def _add_table_block(caption_label: str, caption_text: str, headers: list[str], rows: list[list[str]], footnote: str):
        p_cap = doc.add_paragraph()
        p_cap.paragraph_format.space_before = Pt(8)
        p_cap.paragraph_format.space_after = Pt(3)
        p_cap.paragraph_format.keep_with_next = True
        r_l = p_cap.add_run(f'{caption_label} ')
        _apply_run_font(r_l, primary_font, body_pt, bold=True, rgb=(16, 45, 67))
        r_t = p_cap.add_run(caption_text)
        _apply_run_font(r_t, primary_font, body_pt, rgb=(30, 41, 59))

        tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
        _apply_academic_booktabs_style(tbl)
        for c_idx, h_val in enumerate(headers):
            cell = tbl.rows[0].cells[c_idx]
            _style_table_cell_shading(cell, '102D43')
            cp = cell.paragraphs[0]
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            cp.paragraph_format.space_after = Pt(0)
            rr = cp.add_run(h_val)
            _apply_run_font(rr, primary_font, max(8.5, body_pt - 1.0), bold=True, rgb=(255, 255, 255))
        for r_idx, row_vals in enumerate(rows, start=1):
            for c_idx, val in enumerate(row_vals):
                cell = tbl.rows[r_idx].cells[c_idx]
                if r_idx % 2 == 0:
                    _style_table_cell_shading(cell, 'F6F9FC')
                cp = cell.paragraphs[0]
                cp.alignment = WD_ALIGN_PARAGRAPH.LEFT if c_idx == 0 else WD_ALIGN_PARAGRAPH.CENTER
                cp.paragraph_format.space_after = Pt(0)
                rr = cp.add_run(val)
                _apply_run_font(rr, primary_font, max(8.5, body_pt - 1.0), bold=(r_idx == 1 and c_idx == 0))

        p_fn = doc.add_paragraph()
        p_fn.paragraph_format.space_before = Pt(3)
        p_fn.paragraph_format.space_after = Pt(8)
        r_fn = p_fn.add_run(footnote)
        _apply_run_font(r_fn, primary_font, max(8.5, body_pt - 1.2), italic=True, rgb=(71, 85, 105))

    # Title & Authors
    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_after = Pt(6)
    _apply_run_font(p_title.add_run(SEEDED_ARTICLE_TITLE), primary_font, title_pt, bold=True, rgb=(16, 45, 67))

    p_auth = doc.add_paragraph()
    p_auth.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_auth.paragraph_format.space_after = Pt(4)
    _apply_run_font(
        p_auth.add_run(
            'Jane A. Mwangi*, Department of Biomedical Engineering, Example University, Nairobi, Kenya, '
            'Email: author@example.com\n'
            'Dr. Amina Ochieng, Cardiovascular AI Research Unit, Multition Health Tech, Nairobi, Kenya, '
            'Email: editorial-seed@multitionhealth.com'
        ),
        primary_font,
        body_pt,
    )

    # Abstract & Keywords
    _add_h1('Abstract')
    _add_body(SEEDED_ARTICLE_ABSTRACT)
    _add_h1('Keywords')
    _add_body(
        'Calibration Auditing, Clinical AI Governance, Continuous Glucose Monitoring, '
        'Electrocardiography, Glycemic Variability, Patient-Level Validation'
    )

    # 1. Introduction
    _add_h1('1. Introduction')
    _add_body(
        'Cardiometabolic diseases remain a leading cause of preventable global morbidity, driving rapid adoption of '
        'machine learning systems that interpret 12-lead electrocardiography (ECG) waveforms and continuous glucose '
        'monitoring (CGM) time series [1], [2]. Despite impressive headline discrimination metrics in retrospective '
        'benchmarks, prospective hospital deployments frequently expose substantial drops in diagnostic precision and '
        'probability calibration. A primary root cause of this translational gap is subject-level data leakage, in which '
        'multiple longitudinal recordings from the same patient appear simultaneously across training and evaluation folds [4].'
    )
    _add_body(
        'When deep physiological encoders memorize patient-specific baseline ECG morphology or individual postprandial '
        'glycemic signatures, record-level cross-validation rewards identity recognition rather than generalizable clinical '
        'inference. In this study, we formalize a reproducible, patient-disjoint cross-validation standard that couples '
        'strict subject partitioning with 10-bin probability calibration audits, subgroup parity evaluation, and dual-unit '
        'ambulatory glycemic profiling aligned with international clinical AI governance guidance [3].'
    )

    # 2. Related Work
    _add_h1('2. Related Work')
    _add_body(
        'Prior clinical AI validation reviews have documented widespread leakage across multi-recording cardiac and '
        'metabolic datasets [1], [4]. While contemporary reporting guidelines emphasize external validation, many '
        'published pipelines continue to report aggregate area under the receiver operating characteristic curve (AUROC) '
        'without inspecting calibration reliability or demographic stability. In parallel, glycemic modeling studies '
        'rely on standardized translation between glycated hemoglobin (HbA1c) and estimated average glucose (eAG) [5] '
        'alongside ambulatory Time-in-Range (TIR) thresholds (3.9 to 10.0 mmol/L) to support actionable clinical interpretation [2].'
    )

    # 3. Methodology
    _add_h1('3. Methodology')
    _add_h2('A. Patient-Disjoint Partitioning and Cohort Specification')
    _add_body(
        'All longitudinal 12-lead ECG traces (sampled at 500 Hz) and paired 24-hour CGM sensor streams (5-minute '
        'intervals) were indexed by immutable anonymized subject identifiers prior to preprocessing. Five-fold '
        'stratified group cross-validation guaranteed zero subject overlap between training, threshold-tuning, and '
        'held-out test partitions. Baseline cohort characteristics across the internal and external validation sites '
        'are summarized in Table 1.'
    )
    _add_table_block(
        caption_label='Table 1.',
        caption_text='Summary of Multi-Site Cardiometabolic Cohort Characteristics and Partition Structure.',
        headers=['Cohort Partition', 'Subjects (n)', 'ECG Traces', 'CGM Hours', 'Mean HbA1c (%)', 'Age (yrs, SD)'],
        rows=[
            ['Internal Dev (5-Fold CV)', '618', '1,940', '14,832', '7.4 (1.3)', '56.2 (11.4)'],
            ['External Site B Holdout', '194', '582', '4,656', '7.8 (1.5)', '58.7 (10.9)'],
            ['Diabetes Subgroup (T1D/T2D)', '342', '1,108', '8,208', '8.2 (1.4)', '54.9 (12.1)'],
            ['Normoglycemic Reference', '276', '832', '6,624', '5.5 (0.4)', '57.8 (10.2)'],
        ],
        footnote='Abbreviations: CGM, continuous glucose monitoring; CV, cross-validation; ECG, electrocardiography; HbA1c, glycated hemoglobin; SD, standard deviation.',
    )

    _add_h2('B. Glycemic Translation and Calibration Formulation')
    _add_body(
        'To maintain quantitative consistency between laboratory glycated hemoglobin assays and continuous sensor '
        'readings, estimated average glucose (eAG, in mg/dL) was derived from HbA1c (%) using the standard linear '
        'translation relationship in (1) [5]:'
    )
    _add_ieee_numbered_equation(
        doc, _build_equation_1_eag_xml(size_half_pt), 1, primary_font, body_pt, printable_w, line_spacing
    )
    _add_body(
        'where eAG is expressed in mg/dL (convertible to mmol/L by dividing by 18.018) and HbA1c is expressed as a '
        'percentage. Predictive probability reliability across M = 10 equal-width confidence bins was quantified using '
        'Expected Calibration Error (ECE) as formulated in (2):'
    )
    _add_ieee_numbered_equation(
        doc, _build_equation_2_ece_xml(size_half_pt), 2, primary_font, body_pt, printable_w, line_spacing
    )
    _add_body(
        'where N denotes total evaluated subjects, |Bm| is the sample count in bin m, and acc(Bm) and conf(Bm) '
        'represent empirical event accuracy and mean predicted confidence within bin m, respectively. Post-hoc '
        'temperature scaling was fitted strictly inside each training fold to prevent calibration leakage.'
    )

    # 4. Results
    _add_h1('4. Results')
    _add_body(
        'Table 2 contrasts patient-disjoint cross-validation against naive record-level splitting across internal and '
        'external cohorts. Naive record-level partitioning artificially inflated apparent AUROC by +0.047 (0.961 vs. '
        '0.914) while more than doubling calibration error (ECE 0.068 vs. 0.031, p < 0.001), confirming severe overfitting '
        'to individual subject waveforms. Under strict patient-disjoint evaluation, multimodal ECG + CGM modeling '
        'generalized consistently to the independent External Clinical Cohort (AUROC 0.887, ECE 0.034, Brier score 0.092), '
        'substantially outperforming the baseline logistic risk model (AUROC 0.792).'
    )
    _add_table_block(
        caption_label='Table 2.',
        caption_text='Subject-Level Versus Record-Level Validation Performance Across Cardiometabolic Cohorts.',
        headers=['Evaluation Protocol', 'Subjects (n)', 'AUROC (95% CI)', 'ECE', 'Brier Score', 'p-value'],
        rows=[
            ['Patient-Disjoint (Proposed)', '618', '0.914 (0.892-0.934)', '0.031', '0.084', '<0.001'],
            ['External Clinical Cohort', '194', '0.887 (0.858-0.915)', '0.034', '0.092', '0.003'],
            ['Baseline Logistic Model', '618', '0.792 (0.758-0.824)', '0.052', '0.128', '<0.001'],
            ['Record-Level Split (Leaky)', '618', '0.961 (0.948-0.973)', '0.068', '0.142', 'Ref.'],
        ],
        footnote='Abbreviations: AUROC, area under the receiver operating characteristic curve; CI, confidence interval; ECE, expected calibration error; Ref., reference baseline.',
    )
    _add_body(
        'Discrimination curves and 10-bin calibration reliability diagrams are illustrated in Figure 1. Panel (a) '
        'highlights the tight 95% confidence band of the patient-disjoint model across clinically relevant operating '
        'points, while Panel (b) demonstrates close alignment with the diagonal calibration identity line (calibration '
        'slope = 0.98) across all predicted probability deciles.'
    )
    _add_embedded_sample_figure(
        doc=doc,
        png_bytes=generate_sample_figure_1_png(),
        width_cm=min(15.2, printable_w - 0.6),
        fig_label='Figure 1.',
        caption_body=(
            'Multi-site cardiometabolic validation performance: (a) receiver operating characteristic (ROC) '
            'discrimination curves comparing the proposed internal subject-level ECG + CGM split (AUROC = 0.914) '
            'and external clinical cohort (AUROC = 0.887) against the baseline logistic model (AUROC = 0.792) with '
            'shaded 95% confidence intervals; (b) 10-bin probability calibration reliability diagram with empirical '
            'error bars and prediction density histogram (ECE = 0.031, Brier score = 0.084, calibration slope = 0.98).'
        ),
        primary_font=primary_font,
        body_pt=body_pt,
        line_spacing=line_spacing,
    )
    _add_body(
        'Figure 2 presents the 24-hour ambulatory continuous glucose monitoring profile across the 14-day CGM '
        'subcohort (n = 412 patients). Dual SI (mmol/L) and conventional (mg/dL) axes confirm a Time-in-Range '
        '(3.9 to 10.0 mmol/L) of 78.4%, Time-Above-Range of 17.2%, Time-Below-Range of 4.4%, and a glycemic '
        'coefficient of variation (CV) of 24.1%, capturing expected postprandial excursions following breakfast, '
        'lunch, and dinner markers.'
    )
    _add_embedded_sample_figure(
        doc=doc,
        png_bytes=generate_sample_figure_2_png(),
        width_cm=min(15.2, printable_w - 0.6),
        fig_label='Figure 2.',
        caption_body=(
            '24-hour ambulatory continuous glucose monitoring (CGM) profile (n = 412 patients, 14-day monitoring) '
            'showing cohort mean glucose trajectory with shaded interquartile range (IQR), target Time-in-Range band '
            '(3.9-10.0 mmol/L; 70-180 mg/dL; TIR = 78.4%, TAR = 17.2%, TBR = 4.4%, CV = 24.1%), postprandial meal '
            'markers (breakfast, lunch, dinner), and hypoglycemia (<3.9 mmol/L) and hyperglycemia (>10.0 mmol/L) thresholds.'
        ),
        primary_font=primary_font,
        body_pt=body_pt,
        line_spacing=line_spacing,
    )

    # 5. Discussion
    _add_h1('5. Discussion')
    _add_body(
        'Our findings demonstrate that rigorous patient-disjoint cross-validation is indispensable when evaluating '
        'longitudinal physiological models. Relying on record-level splitting masks substantial probability '
        'miscalibration that can misdirect clinical triage thresholds at the bedside [1], [4]. Coupling ROC analysis '
        'with reliability diagrams and ambulatory CGM dispersion indicators yields transparent pre-deployment evidence '
        'that clinicians and hospital ethics committees can audit directly [3]. Key limitations include the '
        'retrospective nature of external Site B records and the need for prospective multi-season sensor drift monitoring.'
    )

    # 6. Conclusion
    _add_h1('6. Conclusion')
    _add_body(
        'We established a reproducible subject-level validation standard integrating 12-lead ECG morphology and '
        'ambulatory CGM variability with quantitative calibration and subgroup parity checks. Adopting strict '
        'patient-disjoint splitting, standardized eAG translation, and dual-axis physiological visualization eliminates '
        'leakage bias and strengthens clinical readiness prior to prospective hospital trials.'
    )

    # References
    _add_h1('References')
    refs = [
        '[1] A. Ochieng and S. Mutua, "Reproducible clinical ECG validation across multi-site cohorts," Journal of Clinical AI, vol. 14, no. 2, pp. 104-118, 2025.',
        '[2] P. Wanjala and G. Njeri, "Longitudinal glycemic variability and Time-in-Range modeling in diabetes care," Multition J. Diabetes, Endocrinol. Metab. Res., vol. 1, no. 1, pp. 12-26, 2026.',
        '[3] World Health Organization, Ethics and Governance of Artificial Intelligence for Health: Guidance on Clinical Validation. Geneva, Switzerland: WHO Press, 2024.',
        '[4] L. Kariuki, E. Wanjiku, and R. Patel, "Patient-level data splitting for cardiometabolic deep learning," Digital Medicine, vol. 8, no. 4, pp. 410-424, 2025.',
        '[5] D. M. Nathan et al., "Translating the A1C assay into estimated average glucose values," Diabetes Care, vol. 31, no. 8, pp. 1473-1478, 2008.',
        '[6] T. Danne et al., "International consensus on use of continuous glucose monitoring," Diabetes Care, vol. 40, no. 12, pp. 1631-1640, 2017.',
    ]
    for r_txt in refs:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.line_spacing = line_spacing
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.left_indent = Cm(0.65)
        p.paragraph_format.first_line_indent = Cm(-0.65)
        _apply_run_font(p.add_run(r_txt), primary_font, body_pt)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class Command(BaseCommand):
    help = 'Seed academic journals, configurable author templates, publisher branding, and external provider configs.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--refresh-sample',
            action='store_true',
            help='Regenerate the seeded e20260001 sample publication DOCX, verification report, and official branded PDF.',
        )
        parser.add_argument(
            '--sample-article',
            action='store_true',
            help='Also publish one invented article. For development only: visitors would take it for a real one.',
        )

    def handle(self, *args, **options):
        # 1. Seed Journals
        health = Division.objects.get(slug='health')
        j1, _ = Journal.objects.get_or_create(
            code='MJCMAI',
            defaults={
                'division': health,
                'slug': 'multition-journal-cardiovascular-metabolic-ai',
                'title': 'Multition Journal of Cardiovascular & Metabolic AI',
                'short_title': 'Multition J. CardioMetab. AI',
                'tagline': 'Peer-reviewed clinical signal analysis, electrocardiography, and longitudinal metabolic modeling.',
                'description': (
                    'An independent peer-reviewed academic journal publishing original research, validation frameworks, '
                    'and clinical informatics studies in cardiovascular biosignals, cardiometabolic risk modeling, and responsible healthcare AI.'
                ),
                'research_scope': (
                    '12-lead & ambulatory ECG deep learning, arrhythmia detection, continuous glucose monitoring (CGM) analytics, '
                    'patient-level external validation, algorithmic fairness, and clinical safety engineering.'
                ),
                'editorial_board': (
                    'Editor-in-Chief: position open, apply via editorial@multition.com\n'
                    'Associate Editor (Computational Medicine): position open, apply via editorial@multition.com\n'
                    'Clinical Cardiology & Biosignals Editor: position open\n'
                    'Biostatistics & Reproducibility Editor: position open'
                ),
                'publication_frequency': 'Continuous Publishing with Quarterly Compiled Issues',
                'author_guidelines': (
                    'Download the official MJCMAI Microsoft Word (.docx) Author Template before drafting. '
                    'Follow A4 paper, 2.54 cm margins, Times New Roman 10 pt body text, 16 pt title, 1.15 line spacing, '
                    'standardized author affiliation blocks, and IEEE numeric referencing.'
                ),
                'submission_requirements': (
                    'Original unpublished research, ethical approval statement (IRB/ERC), data availability statement, '
                    'conflict-of-interest declaration, AI use disclosure, and anonymized copy for double-blind peer review.'
                ),
                'editorial_policy': (
                    'All manuscripts undergo automated structural compliance verification followed by Stage 2 screening '
                    'and double-blind review by independent reviewers. A named editor makes each decision.'
                ),
                'publication_ethics': (
                    'We ask authors, reviewers and editors to follow the guidance of COPE and the Declaration of Helsinki. '
                    'Authors say how they used AI. Corrections and retractions stay visible on the page of the article.'
                ),
                'review_model': Journal.ReviewModel.DOUBLE_BLIND,
                'required_reviewers_count': 2,
                'citation_style': Journal.CitationStyle.IEEE,
                'ai_screening_enabled': True,
                'ai_review_threshold_pct': Decimal('35.00'),
                'similarity_screening_enabled': True,
                'similarity_review_threshold_pct': Decimal('20.00'),
                'is_featured': True,
                'is_active': True,
            },
        )

        j2, _ = Journal.objects.get_or_create(
            code='MJBECI',
            defaults={
                'division': health,
                'slug': 'multition-journal-biomedical-engineering-clinical-informatics',
                'title': 'Multition Journal of Biomedical Engineering & Clinical Informatics',
                'short_title': 'Multition J. Biomed. Eng. Inform.',
                'tagline': 'Medical imaging systems, hospital interoperability, computational biology, and health data governance.',
                'description': (
                    'A multidisciplinary peer-reviewed journal dedicated to biomedical instrumentation, radiology & pathology AI, '
                    'FHIR/HL7 clinical software architecture, and reproducible computational biology pipelines.'
                ),
                'research_scope': (
                    'Medical imaging pipelines, DICOM/NIfTI analysis, bioinformatics workflows, health data privacy engineering, '
                    'digital health usability, and clinical decision support evaluation.'
                ),
                'editorial_board': (
                    'Editor-in-Chief: position open, apply via editorial@multition.com\n'
                    'Medical Imaging & Pathology AI Editor: position open\n'
                    'Systems Architecture & Reproducibility Editor: position open, apply via editorial@multition.com'
                ),
                'publication_frequency': 'Biannual & Continuous Online Release',
                'author_guidelines': (
                    'Download the unified Multition Official Microsoft Word (.docx) Author Manuscript Template before drafting. '
                    'All Multition journals share one standardized IEEE-style template with A4 paper, 2.54 cm margins, '
                    'Times New Roman 10 pt body text, 16 pt title, 1.15 line spacing, Office Math numbered equations, '
                    'standardized author affiliation blocks, and IEEE numeric referencing.'
                ),
                'submission_requirements': (
                    'Structured manuscript in DOCX format, complete author metadata with ORCID where available, '
                    'reproducibility & data availability statement, and explicit ethics and COI declarations.'
                ),
                'editorial_policy': (
                    'Single-blind peer review with mandatory research integrity inspection, transparent statistical reporting, '
                    'and independent publisher-controlled final typesetting.'
                ),
                'publication_ethics': (
                    'Zero tolerance for data fabrication, citation manipulation, or undisclosed competing interests. '
                    'AI tools may assist language editing when transparently disclosed by authors.'
                ),
                'review_model': Journal.ReviewModel.SINGLE_BLIND,
                'required_reviewers_count': 2,
                'citation_style': Journal.CitationStyle.IEEE,
                'ai_screening_enabled': True,
                'ai_review_threshold_pct': Decimal('35.00'),
                'similarity_screening_enabled': True,
                'similarity_review_threshold_pct': Decimal('20.00'),
                'is_featured': True,
                'is_active': True,
            },
        )

        j3, _ = Journal.objects.get_or_create(
            code='MJDEMR',
            defaults={
                'division': health,
                'slug': 'multition-journal-diabetes-endocrinology-metabolic-research',
                'title': 'Multition Journal of Diabetes, Endocrinology & Metabolic Research',
                'short_title': 'Multition J. Diabetes Metab. Res.',
                'tagline': 'Peer-reviewed diabetes care, continuous glucose monitoring, glycemic variability, and clinical endocrinology.',
                'description': (
                    'A dedicated peer-reviewed academic journal publishing clinical trials, translational endocrinology, '
                    'glycemic modeling, insulin therapeutics, diabetic complication screening, and metabolic health informatics '
                    'with strong representation across East Africa and global research networks.'
                ),
                'research_scope': (
                    'Type 1 and Type 2 diabetes mellitus, gestational diabetes, continuous glucose monitoring (CGM) analytics, '
                    'Time-in-Range (TIR) and HbA1c modeling, automated insulin delivery, diabetic retinopathy and neuropathy '
                    'screening, cardiometabolic risk stratification, and nutritional endocrinology.'
                ),
                'editorial_board': (
                    'Editor-in-Chief (Clinical Endocrinology & Diabetes): position open, apply via editorial@multition.com\n'
                    'Associate Editor (Glycemic Signal Modeling & AI): position open, apply via editorial@multition.com\n'
                    'Diabetology & Microvascular Complications Editor: position open\n'
                    'Metabolic Epidemiology & Biostatistics Editor: position open'
                ),
                'publication_frequency': 'Continuous Publishing with Quarterly Diabetes & Metabolism Issues',
                'author_guidelines': (
                    'Download the unified Multition Official Microsoft Word (.docx) Author Manuscript Template used across '
                    'all Multition journals. Follow the in-manuscript IEEE-style typography table, Office Math numbered '
                    'equations (e.g., eAG/HbA1c and calibration models), SI units (mmol/L and mg/dL), and IEEE numeric citations.'
                ),
                'submission_requirements': (
                    'Original clinical, computational, or translational diabetes research, IRB/ERC ethical approval statement, '
                    'CONSORT/STARD/TRIPOD reporting compliance where applicable, data availability statement, COI disclosure, '
                    'AI use disclosure, and an anonymized manuscript copy for double-blind peer review.'
                ),
                'editorial_policy': (
                    'All manuscripts undergo automated Stage 1 template compliance verification, Stage 2 research integrity '
                    'screening, and double-blind review by independent reviewers. A named editor makes each decision.'
                ),
                'publication_ethics': (
                    'We ask authors, reviewers and editors to follow the guidance of COPE, the Declaration of Helsinki and the '
                    'Data Protection Act of Kenya (2019). Corrections and retractions stay visible on the page of the article.'
                ),
                'review_model': Journal.ReviewModel.DOUBLE_BLIND,
                'required_reviewers_count': 2,
                'citation_style': Journal.CitationStyle.IEEE,
                'ai_screening_enabled': True,
                'ai_review_threshold_pct': Decimal('35.00'),
                'similarity_screening_enabled': True,
                'similarity_review_threshold_pct': Decimal('20.00'),
                'is_featured': True,
                'is_active': True,
            },
        )

        # Ensure existing journals align cleanly with the unified IEEE-style author template
        if j2.citation_style != Journal.CitationStyle.IEEE:
            j2.citation_style = Journal.CitationStyle.IEEE
            j2.save(update_fields=['citation_style', 'updated_at'])

        # 2. Seed ONE Unified Official Author Template shared across ALL Multition journals (Design #1)
        # Deactivate any legacy separate per-journal v1.0 templates so all journals resolve to the unified standard.
        JournalAuthorTemplate.objects.filter(is_universal=False, version_label='v1.0', is_active=True).update(
            is_active=False
        )

        unified_tpl, _ = JournalAuthorTemplate.objects.get_or_create(
            is_universal=True,
            journal=None,
            version_label='v1.0',
            defaults={
                'title': 'Multition Unified Official Author Manuscript Template (IEEE-Style v1.0)',
                'description': (
                    'Single official Microsoft Word (.docx) manuscript template shared across all Multition journals. '
                    'Includes IEEE-style in-manuscript font & type size explanations, '
                    'a Type Sizes summary table, and numbered Word Office Math equations (1) and (2).'
                ),
                'is_active': True,
            },
        )
        TemplateFormattingRule.objects.get_or_create(
            template=unified_tpl,
            defaults={
                'paper_size': TemplateFormattingRule.PaperSize.A4,
                'margin_top_cm': Decimal('2.54'),
                'margin_bottom_cm': Decimal('2.54'),
                'margin_left_cm': Decimal('2.54'),
                'margin_right_cm': Decimal('2.54'),
                'columns_count': 1,
                'require_page_numbers': True,
                'allowed_font_families': 'Times New Roman',
                'body_font_size_pt': Decimal('10.0'),
                'title_font_size_pt': Decimal('16.0'),
                'heading1_font_size_pt': Decimal('12.0'),
                'heading2_font_size_pt': Decimal('11.0'),
                'line_spacing': Decimal('1.15'),
                'paragraph_space_after_pt': Decimal('6.0'),
                'preferred_alignment': TemplateFormattingRule.AlignmentChoice.JUSTIFY,
                'citation_style': Journal.CitationStyle.IEEE,
                'min_references_count': 5,
                'min_image_dpi': 150,
            },
        )
        generate_and_attach_template_files(unified_tpl, overwrite=True)

        # 3. Seed Publisher Brand Templates (Design #2 - Visibly distinct official PDF layout per journal)
        brand1, _ = PublisherBrandTemplate.objects.get_or_create(
            journal=j1,
            name='MJCMAI Official Navy & Clinical Teal Layout',
            defaults={
                'publisher_name': 'Multition Academic Press (Multition Health Tech)',
                'primary_color_hex': '#102D43',
                'accent_color_hex': '#159A9C',
                'tint_color_hex': '#F1F6FA',
                'banner_style': PublisherBrandTemplate.BannerStyle.NAVY_ACCENT,
                'is_active': True,
            },
        )
        PublisherBrandTemplate.objects.get_or_create(
            journal=j2,
            name='MJBECI Clinical Teal Editorial Layout',
            defaults={
                'publisher_name': 'Multition Academic Press (Multition Health Tech)',
                'primary_color_hex': '#0F3D4C',
                'accent_color_hex': '#0D9488',
                'tint_color_hex': '#EFFAF8',
                'banner_style': PublisherBrandTemplate.BannerStyle.TEAL_EDITORIAL,
                'is_active': True,
            },
        )
        PublisherBrandTemplate.objects.get_or_create(
            journal=j3,
            name='MJDEMR Diabetes & Metabolic Emerald Editorial Layout',
            defaults={
                'publisher_name': 'Multition Academic Press (Multition Health Tech)',
                'primary_color_hex': '#0D3B3E',
                'accent_color_hex': '#0F766E',
                'tint_color_hex': '#ECFDF5',
                'banner_style': PublisherBrandTemplate.BannerStyle.TEAL_EDITORIAL,
                'is_active': True,
            },
        )

        # The journals of the other departments, with their own layouts
        open_department_journals()

        # 4. Seed External Screening & DOI Provider Configurations (Honest Not-Connected Defaults)
        ExternalProviderConfig.objects.get_or_create(
            service_type=ExternalProviderConfig.ServiceType.AI_DETECTION,
            defaults={
                'provider_name': 'External AI Detection API (Configure GPTZero / Originality / Custom)',
                'api_base_url': '',
                'api_key_env_var': 'PUBLISHING_AI_DETECTOR_API_KEY',
                'default_threshold_pct': Decimal('35.00'),
                'is_enabled': False,
            },
        )
        ExternalProviderConfig.objects.get_or_create(
            service_type=ExternalProviderConfig.ServiceType.PLAGIARISM_SIMILARITY,
            defaults={
                'provider_name': 'External Similarity API (Configure iThenticate / Copyleaks / Turnitin)',
                'api_base_url': '',
                'api_key_env_var': 'PUBLISHING_SIMILARITY_API_KEY',
                'default_threshold_pct': Decimal('20.00'),
                'is_enabled': False,
            },
        )
        ExternalProviderConfig.objects.get_or_create(
            service_type=ExternalProviderConfig.ServiceType.DOI_CROSSREF,
            defaults={
                'provider_name': 'Crossref DOI Deposit API',
                'api_base_url': '',
                'api_key_env_var': 'PUBLISHING_CROSSREF_API_KEY',
                'is_enabled': False,
            },
        )
        ExternalProviderConfig.objects.get_or_create(
            service_type=ExternalProviderConfig.ServiceType.READING_HELP,
            defaults={
                'provider_name': 'Google Gemini',
                'api_base_url': ExternalProviderConfig.READING_HELP_ADDRESS,
                'api_key_env_var': 'PUBLISHING_GEMINI_API_KEY',
                'retention_policy_note': 'Only with a paid Google project. See docs/READING_HELP.md.',
                'is_enabled': False,
            },
        )

        # 5. One invented article, so that a development copy has something to show
        if options['sample_article'] or options['refresh_sample']:
            self._sample_article(j1, unified_tpl, brand1, refresh=options['refresh_sample'])

        self.stdout.write(
            self.style.SUCCESS(
                f'Seeded Multition Academic Publishing: {Journal.objects.count()} journals, '
                f'{JournalAuthorTemplate.objects.count()} author templates, '
                f'{PublisherBrandTemplate.objects.count()} brand templates, '
                f'{PublicationRecord.objects.filter(is_published=True).count()} live branded publication(s).'
            )
        )

    def _sample_article(self, j1, unified_tpl, brand1, *, refresh):
        seed_user, _ = User.objects.get_or_create(
            email='editorial-seed@multitionhealth.com',
            defaults={'full_name': 'Dr. Amina Ochieng', 'is_active': True},
        )
        AuthorProfile.objects.get_or_create(
            user=seed_user,
            defaults={
                'affiliation': 'Multition Health Tech Research Institute',
                'department': 'Cardiovascular & Metabolic AI Division',
                'city': 'Nairobi',
                'country': 'Kenya',
                'orcid': '0000-0002-1825-0097',
            },
        )

        existing_pub = PublicationRecord.objects.select_related('manuscript').filter(article_number='e20260001').first()
        if existing_pub is None:
            ms = Manuscript.objects.create(
                journal=j1,
                template_version=unified_tpl,
                submitting_author=seed_user,
                assigned_editor=seed_user,
                title=SEEDED_ARTICLE_TITLE,
                abstract=SEEDED_ARTICLE_ABSTRACT,
                keywords='Calibration Auditing, Clinical AI Governance, Continuous Glucose Monitoring, Electrocardiography, Glycemic Variability, Patient-Level Validation',
                funding_declaration='Supported internally by Multition Health Tech Research Infrastructure.',
                coi_declaration='The authors declare no competing financial interests.',
                ethical_approval_info='Methodological validation using de-identified public benchmark datasets (IRB exempt).',
                data_availability_statement='Benchmark split manifests and verification protocols are archived in the Multition Repository.',
                ai_use_disclosure_type=Manuscript.AIDisclosureType.NONE,
                status=Manuscript.Status.PUBLISHED,
                accepted_at=timezone.now(),
                published_at=timezone.now(),
            )
            ManuscriptAuthor.objects.create(
                manuscript=ms,
                order=1,
                full_name='Jane A. Mwangi',
                department='Department of Biomedical Engineering',
                affiliation='Example University',
                city='Nairobi',
                country='Kenya',
                email='author@example.com',
                orcid='0000-0002-1825-0097',
                is_corresponding=True,
            )
            ManuscriptAuthor.objects.create(
                manuscript=ms,
                order=2,
                full_name='Dr. Amina Ochieng',
                department='Cardiovascular AI Research Unit',
                affiliation='Multition Health Tech',
                city='Nairobi',
                country='Kenya',
                email='editorial-seed@multitionhealth.com',
                is_corresponding=False,
            )
            docx_bytes = _build_seeded_published_article_docx_bytes(unified_tpl)
            ver = ManuscriptVersion.objects.create(
                manuscript=ms,
                version_number=1,
                template_version=unified_tpl,
                file_format=ManuscriptVersion.FileFormat.DOCX,
                uploaded_by=seed_user,
            )
            ver.manuscript_file.save('seed_mjcmai_e20260001.docx', ContentFile(docx_bytes), save=True)
            run_template_verification(ver)
            EditorialDecisionRecord.objects.create(
                manuscript=ms,
                manuscript_version=ver,
                editor=seed_user,
                round_number=1,
                decision=EditorialDecisionRecord.Decision.ACCEPT,
                decision_letter='Accepted following independent methodological review and reproducibility verification.',
            )
            pub = PublicationRecord.objects.create(
                manuscript=ms,
                journal=j1,
                brand_template=brand1,
                article_number='e20260001',
                volume='1',
                issue='1',
                page_range='1-5',
                publication_date=timezone.now().date(),
                doi='',
                doi_status=PublicationRecord.DOIStatus.PENDING_REGISTRATION,
                is_published=True,
                published_at=timezone.now(),
            )
            finalize_official_publication_pdf(pub, seed_user)
        elif refresh:
            ms = existing_pub.manuscript
            ms.title = SEEDED_ARTICLE_TITLE
            ms.abstract = SEEDED_ARTICLE_ABSTRACT
            ms.keywords = 'Calibration Auditing, Clinical AI Governance, Continuous Glucose Monitoring, Electrocardiography, Glycemic Variability, Patient-Level Validation'
            ms.save(update_fields=['title', 'abstract', 'keywords', 'updated_at'])
            ver = ms.latest_version
            if ver is not None:
                docx_bytes = _build_seeded_published_article_docx_bytes(unified_tpl)
                ver.manuscript_file.save('seed_mjcmai_e20260001.docx', ContentFile(docx_bytes), save=True)
                run_template_verification(ver)
            existing_pub.page_range = '1-5'
            existing_pub.save(update_fields=['page_range', 'updated_at'])
            finalize_official_publication_pdf(existing_pub, seed_user)
