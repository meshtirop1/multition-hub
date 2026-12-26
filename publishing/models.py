import hashlib
import os
import re
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from divisions.visibility import DivisionRecordQuerySet, in_public_division, is_public_division
from multition.certificates.batches import CertificateBatchBase, CertificateBatchItemBase
from multition.certificates.numbers import new_reviewer_number
from multition.plain_text import refuse_control_characters
from publishing.journal_sites import validate_name_format, validate_name_not_reserved
from publishing.provider_rules import provider_problems


def default_required_sections() -> list[str]:
    return [
        'Abstract',
        'Keywords',
        'Introduction',
        'Methodology',
        'Results',
        'Discussion',
        'Conclusion',
        'References',
    ]


def default_optional_sections() -> list[str]:
    return [
        'Related Work',
        'Acknowledgements',
        'Funding Information',
        'Conflict of Interest',
        'Data Availability',
        'Ethical Approval',
    ]


class JournalQuerySet(DivisionRecordQuerySet):
    def public(self):
        """
        Journals with a public page. A journal that has published an article keeps its page when its division
        goes back to draft, because papers and DOIs are permanent.
        """
        published = PublicationRecord.objects.filter(journal=models.OuterRef('pk'), is_published=True)
        return self.filter(in_public_division() | models.Q(models.Exists(published)), is_active=True)

    def accepting_submissions(self):
        return self.in_public_division().filter(is_active=True, takes_new_papers=True)

    def by_division(self):
        """In the order of the menus, for lists with one heading for each division."""
        return self.select_related('division').order_by('division__order', 'division__name', '-is_featured', 'title')


class Journal(models.Model):
    """Independently configurable academic journal managed by the publishing organization."""

    class ReviewModel(models.TextChoices):
        SINGLE_BLIND = 'single_blind', 'Single-Blind Peer Review'
        DOUBLE_BLIND = 'double_blind', 'Double-Blind Peer Review'
        OPEN_REVIEW = 'open_review', 'Open Peer Review'

    class CitationStyle(models.TextChoices):
        IEEE = 'IEEE', 'IEEE Numeric ([1])'
        APA = 'APA', 'APA Author-Year (Author, 2026)'
        VANCOUVER = 'Vancouver', 'Vancouver Numeric'
        HARVARD = 'Harvard', 'Harvard Author-Year'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    division = models.ForeignKey(
        'divisions.Division',
        on_delete=models.PROTECT,
        related_name='journals',
    )
    code = models.CharField(max_length=24, unique=True, help_text='Short uppercase code, e.g. MJCMAI')
    slug = models.SlugField(max_length=120, unique=True)
    subdomain = models.CharField(
        'own web address',
        max_length=40,
        unique=True,
        null=True,
        blank=True,
        validators=[validate_name_format, validate_name_not_reserved],
        help_text='The word before the domain: health gives health.multition.com. Leave empty for none.',
    )
    title = models.CharField(max_length=220, validators=[refuse_control_characters])
    short_title = models.CharField(max_length=100, blank=True)
    tagline = models.CharField(max_length=260, blank=True)
    description = models.TextField()
    research_scope = models.TextField(help_text='Topics, disciplines, and accepted article categories.')
    editorial_board = models.TextField(
        blank=True,
        help_text='Editorial board members (one per line: Name, Role, Institution, Country).',
    )
    issn_print = models.CharField(max_length=24, blank=True, help_text='Assigned Print ISSN (leave blank if pending).')
    issn_electronic = models.CharField(
        max_length=24,
        blank=True,
        help_text='Assigned Electronic eISSN (leave blank if pending).',
    )
    publication_frequency = models.CharField(max_length=80, default='Continuous / Quarterly Issues')
    author_guidelines = models.TextField(blank=True)
    submission_requirements = models.TextField(blank=True)
    editorial_policy = models.TextField(blank=True)
    publication_ethics = models.TextField(blank=True)
    review_model = models.CharField(max_length=20, choices=ReviewModel.choices, default=ReviewModel.DOUBLE_BLIND)
    required_reviewers_count = models.PositiveSmallIntegerField(default=2)
    citation_style = models.CharField(max_length=20, choices=CitationStyle.choices, default=CitationStyle.IEEE)
    ai_screening_enabled = models.BooleanField(default=True)
    ai_review_threshold_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('35.00'),
        help_text='Manuscripts exceeding this AI score are flagged for human editorial review (never auto-rejected).',
    )
    ai_policy_statement = models.TextField(
        default=(
            'Authors must disclose any AI-assisted proofreading, language editing, or analytical assistance. '
            'AI detection scores are advisory signals reviewed by human editors and never trigger automatic rejection.'
        )
    )
    similarity_screening_enabled = models.BooleanField(default=True)
    similarity_review_threshold_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('20.00'),
        help_text='Similarity threshold flagging manuscripts for editorial review.',
    )
    doi_prefix = models.CharField(
        max_length=60,
        blank=True,
        help_text='Official Crossref DOI prefix when registered (never invent DOIs).',
    )
    article_types = models.JSONField(
        default=list,
        blank=True,
        help_text='Accepted article categories (e.g. Original Research, Systematic Review, Clinical Trial, Methodology).',
    )
    license_name = models.CharField(max_length=80, default='CC BY 4.0 International')
    open_access_model = models.CharField(
        max_length=24,
        choices=[
            ('open_access', 'Diamond / Gold Open Access'),
            ('hybrid', 'Hybrid Open Access'),
            ('subscription', 'Subscription'),
        ],
        default='open_access',
    )
    submission_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    publication_fee_apc = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    fee_currency = models.CharField(max_length=8, default='USD')
    fee_policy_statement = models.TextField(
        blank=True,
        default='No submission or article processing charges (Diamond Open Access) unless explicitly listed above. Fee waivers are handled strictly outside editorial and peer review decisions.',
    )
    review_deadline_days = models.PositiveSmallIntegerField(default=14)
    reading_help_enabled = models.BooleanField(
        'reading help from Gemini for reviewers',
        default=False,
        help_text=(
            'Reviewers may ask Gemini to read a paper with them, if its author agreed. Google then receives the text '
            'of the copy without names. Read docs/READING_HELP.md before you switch this on.'
        ),
    )
    policy_version = models.CharField(max_length=24, default='v2.0')
    is_featured = models.BooleanField(default=True)
    is_active = models.BooleanField(
        default=True,
        help_text=(
            'Off hides the journal and everything it published: its pages, articles, PDF files and library records. '
            'The DOIs of its articles then lead to a missing page. To close a journal and keep its articles public, '
            'switch off "Takes new papers" instead.'
        ),
    )
    takes_new_papers = models.BooleanField(
        default=True, help_text='Off for a journal that only keeps older articles. Its public pages stay.'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = JournalQuerySet.as_manager()

    DEFAULT_ARTICLE_TYPES = [
        'Original Research',
        'Methodology & Validation',
        'Systematic Review',
        'Clinical Trial',
        'Short Communication',
        'Case Report',
    ]

    def allowed_article_types(self) -> list[str]:
        if isinstance(self.article_types, list) and self.article_types:
            return [str(x).strip() for x in self.article_types if str(x).strip()]
        return list(self.DEFAULT_ARTICLE_TYPES)

    class Meta:
        ordering = ['-is_featured', 'title']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)[:110]
        if self.code:
            self.code = self.code.strip().upper()
        # Two journals without an address must not collide.
        self.subdomain = (self.subdomain or '').strip().lower() or None
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('publishing:journal_detail', kwargs={'slug': self.slug})

    @property
    def accepts_submissions(self) -> bool:
        """The same rule as ``accepting_submissions``. Fetch ``division`` with lists."""
        return self.is_active and self.takes_new_papers and is_public_division(self.division)

    @property
    def active_author_template(self):
        specific = self.author_templates.filter(is_active=True).order_by('-created_at').first()
        if specific is not None:
            return specific
        return JournalAuthorTemplate.objects.filter(is_universal=True, is_active=True).order_by('-created_at').first()

    @property
    def active_brand_template(self):
        return self.brand_templates.filter(is_active=True).order_by('-updated_at').first()

    def editorial_board_lines(self) -> list[str]:
        return [line.strip() for line in (self.editorial_board or '').splitlines() if line.strip()]

    def __str__(self):
        return f'{self.code} - {self.title}'


class JournalAuthorTemplateQuerySet(models.QuerySet):
    def public(self):
        """Templates of journals that take new papers, and the shared ones."""
        own = models.Q(journal__in=Journal.objects.accepting_submissions())
        return self.filter(models.Q(is_universal=True) | own, is_active=True)


class JournalAuthorTemplate(models.Model):
    """
    Downloadable author submission template (Design #1).
    Supports a single unified Multition master template shared across all journals (is_universal=True),
    as well as optional journal-specific overrides. Existing manuscripts always retain the exact template
    version against which they were submitted.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    journal = models.ForeignKey(
        Journal,
        on_delete=models.CASCADE,
        related_name='author_templates',
        null=True,
        blank=True,
        help_text='Leave blank and check "Universal Template" to apply this single template across all Multition journals.',
    )
    is_universal = models.BooleanField(
        default=False,
        help_text='When enabled, this single official template applies to all active journals (unless a journal defines an active override).',
    )
    version_label = models.CharField(max_length=32, default='v1.0', help_text='e.g. v1.0, v2.1')
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    docx_file = models.FileField(
        upload_to='publishing/templates/docx/',
        blank=True,
        help_text='Official Microsoft Word (.docx) template. Auto-generated from formatting rules if left blank.',
    )
    guidelines_pdf_file = models.FileField(
        upload_to='publishing/templates/guidelines/',
        blank=True,
        help_text='Downloadable PDF guidelines reference matching this template version.',
    )
    is_active = models.BooleanField(default=True)
    self_test_passed = models.BooleanField(
        default=False,
        help_text='Confirmed by running the blank template DOCX against its own TemplateFormattingRule before activation.',
    )
    self_test_checked_at = models.DateTimeField(null=True, blank=True)
    self_test_notes = models.TextField(blank=True)
    download_count = models.PositiveIntegerField(default=0)
    published_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_author_templates',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = JournalAuthorTemplateQuerySet.as_manager()

    class Meta:
        ordering = ['-is_universal', 'journal__title', '-created_at']
        indexes = [
            models.Index(fields=['is_universal', 'is_active', '-created_at'], name='pub_tpl_univ_active_idx'),
            models.Index(fields=['journal', 'is_active', '-created_at'], name='pub_tpl_jrnl_active_idx'),
        ]

    @property
    def scope_code(self) -> str:
        if self.journal_id:
            return self.journal.code
        return 'MULTITION-ALL'

    @property
    def scope_title(self) -> str:
        if self.journal_id:
            return self.journal.title
        return 'Multition Academic Press (All Journals Unified Standard)'

    @property
    def review_model_summary(self) -> str:
        if self.journal_id:
            return self.journal.get_review_model_display()
        return 'Peer-Reviewed Across All Active Multition Journals'

    @property
    def ai_policy_summary(self) -> str:
        if self.journal_id:
            return self.journal.ai_policy_statement
        return (
            'Authors must disclose any AI-assisted proofreading, language editing, or analytical assistance. '
            'Automated formatting and AI-screening outputs are reviewed by human editors and never trigger automatic rejection.'
        )

    def __str__(self):
        return f'{self.scope_code} Author Template {self.version_label}'


class TemplateFormattingRule(models.Model):
    """
    Admin-configurable formatting & structural rules tied to a specific JournalAuthorTemplate version.
    Nothing is hardcoded in the verification engine; every threshold and requirement is read from this record.
    """

    class PaperSize(models.TextChoices):
        A4 = 'A4', 'A4 (210 x 297 mm)'
        LETTER = 'LETTER', 'US Letter (215.9 x 279.4 mm)'

    class AlignmentChoice(models.TextChoices):
        JUSTIFY = 'justify', 'Justified'
        LEFT = 'left', 'Left Aligned'
        ANY = 'any', 'Flexible (Left or Justified)'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    template = models.OneToOneField(
        JournalAuthorTemplate,
        on_delete=models.CASCADE,
        related_name='formatting_rules',
    )
    paper_size = models.CharField(max_length=16, choices=PaperSize.choices, default=PaperSize.A4)
    margin_top_cm = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('2.54'))
    margin_bottom_cm = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('2.54'))
    margin_left_cm = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('2.54'))
    margin_right_cm = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('2.54'))
    margin_tolerance_cm = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('0.20'))
    columns_count = models.PositiveSmallIntegerField(default=1, help_text='1 for single-column, 2 for two-column.')
    require_page_numbers = models.BooleanField(default=True)

    allowed_font_families = models.CharField(
        max_length=240,
        default='Times New Roman',
        help_text='Comma-separated accepted font names (e.g. Times New Roman, Liberation Serif).',
    )
    body_font_size_pt = models.DecimalField(max_digits=4, decimal_places=1, default=Decimal('10.0'))
    body_font_tolerance_pt = models.DecimalField(max_digits=3, decimal_places=1, default=Decimal('0.5'))
    title_font_size_pt = models.DecimalField(max_digits=4, decimal_places=1, default=Decimal('16.0'))
    heading1_font_size_pt = models.DecimalField(max_digits=4, decimal_places=1, default=Decimal('12.0'))
    heading2_font_size_pt = models.DecimalField(max_digits=4, decimal_places=1, default=Decimal('11.0'))
    line_spacing = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('1.15'))
    line_spacing_tolerance = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('0.15'))
    paragraph_space_after_pt = models.DecimalField(max_digits=4, decimal_places=1, default=Decimal('6.0'))
    preferred_alignment = models.CharField(
        max_length=16,
        choices=AlignmentChoice.choices,
        default=AlignmentChoice.JUSTIFY,
    )
    max_first_line_indent_cm = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('1.50'))

    required_sections = models.JSONField(
        default=default_required_sections,
        help_text='List of mandatory section headings checked by the verification engine.',
    )
    optional_sections = models.JSONField(
        default=default_optional_sections,
        help_text='List of recommended or optional section headings included in the template.',
    )
    min_abstract_words = models.PositiveSmallIntegerField(default=80)
    max_abstract_words = models.PositiveSmallIntegerField(default=350)
    min_keywords_count = models.PositiveSmallIntegerField(default=3)

    require_author_full_name = models.BooleanField(default=True)
    require_author_affiliation = models.BooleanField(default=True)
    require_author_city_country = models.BooleanField(default=True)
    require_author_email = models.BooleanField(default=True)
    require_corresponding_author = models.BooleanField(default=True)

    require_figure_captions = models.BooleanField(default=True)
    require_table_captions = models.BooleanField(default=True)
    min_image_dpi = models.PositiveSmallIntegerField(default=150)
    min_image_width_px = models.PositiveSmallIntegerField(default=300)

    citation_style = models.CharField(
        max_length=20,
        choices=Journal.CitationStyle.choices,
        default=Journal.CitationStyle.IEEE,
    )
    min_references_count = models.PositiveSmallIntegerField(default=5)
    require_in_text_citations = models.BooleanField(default=True)
    rule_severities = models.JSONField(
        default=dict,
        blank=True,
        help_text='Optional mapping of check_name -> blocking | warning | info overriding default severity tiers.',
    )

    updated_at = models.DateTimeField(auto_now=True)

    DEFAULT_RULE_SEVERITIES = {
        'DOCX Package Integrity': 'blocking',
        'PDF Package Integrity': 'blocking',
        'Scanned / Image-Only PDF Detection': 'blocking',
        'Paper Dimensions': 'blocking',
        'PDF Paper Dimensions': 'blocking',
        'Page Margins': 'blocking',
        'Column Layout': 'blocking',
        'Page Numbering': 'blocking',
        'Font Family Compliance': 'blocking',
        'Body Font Size': 'blocking',
        'Paper Title Formatting': 'blocking',
        'Structured Heading Styles': 'warning',
        'Line Spacing': 'blocking',
        'Text Alignment & Paragraph Indentation': 'info',
        'Table Formatting & Captions': 'blocking',
        'Figures, Captions & Image Resolution': 'blocking',
        'Required Manuscript Sections': 'blocking',
        'Abstract Length': 'warning',
        'Keywords Completeness': 'blocking',
        'Standardized Author & Affiliation Block': 'blocking',
        'Reference List Completeness': 'blocking',
        'In-Text Citation Presence': 'warning',
        'Hidden Text & Prompt-Injection Hygiene': 'blocking',
        'Tracked Changes & Markup Cleanliness': 'warning',
        'Floating Textbox Usage': 'info',
    }

    def severity_for_check(self, check_name: str) -> str:
        if isinstance(self.rule_severities, dict) and check_name in self.rule_severities:
            val = str(self.rule_severities[check_name]).strip().lower()
            if val in {'blocking', 'warning', 'info'}:
                return val
        if check_name.startswith('Citation Style Consistency'):
            return 'warning'
        return self.DEFAULT_RULE_SEVERITIES.get(check_name, 'warning')

    def allowed_fonts_list(self) -> list[str]:
        return [f.strip() for f in self.allowed_font_families.split(',') if f.strip()]

    def __str__(self):
        return f'Rules for {self.template}'


class PublisherBrandTemplate(models.Model):
    """
    Official Publisher Branded Publication Design (Design #2).
    Visibly distinct from the Author Submission Template and strictly controlled by the organization.
    """

    class LayoutStyle(models.TextChoices):
        SINGLE_COLUMN = 'single_column_editorial', 'Single-Column Editorial Monograph'
        TWO_COLUMN = 'two_column_academic', 'Two-Column Academic Journal'

    class BannerStyle(models.TextChoices):
        NAVY_ACCENT = 'navy_accent', 'Deep Navy Masthead with Teal Rule'
        TEAL_EDITORIAL = 'teal_editorial', 'Clinical Teal Banner with Slate Accent'
        CLASSIC_BORDERED = 'classic_bordered', 'Classic Academic Framed Header'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    journal = models.ForeignKey(Journal, on_delete=models.CASCADE, related_name='brand_templates')
    name = models.CharField(max_length=160, default='Official Branded Publication Layout')
    publisher_name = models.CharField(
        max_length=180, default='Multition Academic Press (Multition Health Tech)', validators=[refuse_control_characters]
    )
    logo_file = models.FileField(
        upload_to='publishing/branding/logos/',
        blank=True,
        help_text='Optional PNG/JPG publisher or journal logo embedded on the official PDF masthead.',
    )
    primary_color_hex = models.CharField(max_length=16, default='#102D43')
    accent_color_hex = models.CharField(max_length=16, default='#159A9C')
    tint_color_hex = models.CharField(max_length=16, default='#F1F6FA')
    heading_font = models.CharField(max_length=60, default='Helvetica-Bold')
    body_font = models.CharField(max_length=60, default='Times-Roman')
    layout_style = models.CharField(max_length=32, choices=LayoutStyle.choices, default=LayoutStyle.SINGLE_COLUMN)
    banner_style = models.CharField(max_length=32, choices=BannerStyle.choices, default=BannerStyle.NAVY_ACCENT)
    header_text = models.CharField(
        max_length=200,
        default='{journal_title} | Vol. {volume}, Issue {issue} ({year})',
    )
    footer_text = models.CharField(
        max_length=220,
        default='Published by {publisher_name} | Article {article_number}',
    )
    copyright_statement = models.CharField(
        max_length=260,
        default='Copyright (c) {year} The Authors. Published under Creative Commons Attribution 4.0 (CC BY 4.0).',
    )
    license_name = models.CharField(max_length=80, default='CC BY 4.0 International')
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['journal__title', '-updated_at']

    def __str__(self):
        return f'{self.journal.code} Publisher Brand ({self.name})'


class ExternalProviderConfig(models.Model):
    """
    Admin-configurable external integration registry for AI detection, similarity screening, and DOI registration.
    Secrets are NEVER stored in the database; only the environment variable name is stored.
    """

    class ServiceType(models.TextChoices):
        AI_DETECTION = 'ai_detection', 'AI-Generated Content Detection'
        PLAGIARISM_SIMILARITY = 'plagiarism_similarity', 'Plagiarism & Text Similarity Checking'
        DOI_CROSSREF = 'doi_crossref', 'DOI Registration Agency (e.g. Crossref)'
        READING_HELP = 'reading_help', 'Reading help for reviewers (Gemini)'

    # Reading help sends an unpublished paper, so its address and the kind of variable are fixed.
    READING_HELP_ADDRESS = 'https://generativelanguage.googleapis.com'
    READING_HELP_VARIABLE = re.compile(r'PUBLISHING_GEMINI[A-Z0-9_]*')

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    service_type = models.CharField(max_length=32, choices=ServiceType.choices, unique=True)
    provider_name = models.CharField(max_length=140)
    api_base_url = models.URLField(blank=True, help_text='HTTPS endpoint for the external screening or DOI API.')
    api_key_env_var = models.CharField(
        max_length=100,
        blank=True,
        help_text='Environment variable name holding the secret API key (e.g. PUBLISHING_AI_API_KEY). Never hardcode secrets.',
    )
    account_identifier = models.CharField(
        max_length=140,
        blank=True,
        help_text='Optional organization account ID, Crossref depositor email, or workspace slug.',
    )
    default_threshold_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('25.00'))
    retention_policy_note = models.TextField(
        blank=True,
        default='Submitted manuscripts are transmitted only with active credentials and subject to provider zero-retention academic agreements.',
    )
    is_enabled = models.BooleanField(default=False)
    paid_project_confirmed = models.BooleanField(
        'the key belongs to a paid Google project',
        default=False,
        help_text=(
            'Only for reading help. Tick this after you have seen active billing on the Google project of the key. '
            'Google may read and reuse what an unpaid project sends, so without this tick no paper is sent.'
        ),
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['service_type']

    def setting_problems(self) -> dict[str, str]:
        if self.service_type != self.ServiceType.READING_HELP:
            return provider_problems(self.service_type, self.api_base_url, self.api_key_env_var)
        problems = {}
        if self.api_base_url.rstrip('/') != self.READING_HELP_ADDRESS:
            problems['api_base_url'] = f'Reading help only uses {self.READING_HELP_ADDRESS}'
        if not self.READING_HELP_VARIABLE.fullmatch(self.api_key_env_var or ''):
            problems['api_key_env_var'] = (
                'Write the name of the variable, not the key. The name starts with PUBLISHING_GEMINI, for example '
                'PUBLISHING_GEMINI_API_KEY.'
            )
        return problems

    def clean(self):
        super().clean()
        problems = self.setting_problems()
        if self.service_type == self.ServiceType.READING_HELP and self.is_enabled and not self.paid_project_confirmed:
            problems['paid_project_confirmed'] = 'Confirm this before you enable reading help.'
        if problems:
            raise ValidationError(problems)

    @property
    def _reading_help_problem(self) -> str:
        """What is missing for reading help. Asked again before each call, because a row can be saved without ``clean``."""
        if self.service_type != self.ServiceType.READING_HELP:
            return ''
        if self.api_base_url.rstrip('/') != self.READING_HELP_ADDRESS:
            return 'the address is not the one of Gemini'
        if not self.READING_HELP_VARIABLE.fullmatch(self.api_key_env_var or ''):
            return 'the name of the variable must start with PUBLISHING_GEMINI'
        return '' if self.paid_project_confirmed else 'nobody confirmed that the Google project is paid'

    def get_api_key(self) -> str:
        """The key, or an empty string. Settings that are not allowed get none, also when they were saved long ago."""
        env_name = (self.api_key_env_var or '').strip()
        if not env_name or self.setting_problems():
            return ''
        return os.environ.get(env_name, '').strip()

    @property
    def is_connected(self) -> bool:
        return bool(
            self.is_enabled and self.api_base_url and not self._reading_help_problem and self.get_api_key()
        )

    @property
    def connection_label(self) -> str:
        if not self.is_enabled:
            return 'Disabled in Admin'
        if self._reading_help_problem:
            return f'Not Yet Connected ({self._reading_help_problem})'
        if self.setting_problems():
            return 'Not connected (the address or the key name is not allowed)'
        if not self.api_base_url or not self.get_api_key():
            return f'Not Yet Connected (set {self.api_key_env_var or "API key env var"})'
        return 'Connected'

    def __str__(self):
        return f'{self.get_service_type_display()}: {self.provider_name}'


class AuthorProfile(models.Model):
    """Academic profile attached to an accounts.User."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='publishing_profile',
    )
    affiliation = models.CharField(max_length=220, blank=True, help_text='University, hospital, or research institute')
    department = models.CharField(max_length=180, blank=True, help_text='Department or faculty')
    city = models.CharField(max_length=100, blank=True)
    country = models.CharField(max_length=100, blank=True)
    orcid = models.CharField(max_length=40, blank=True, help_text='e.g. 0000-0002-1825-0097')
    orcid_verified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='Set when the author proved ownership of this ORCID iD by signing in at orcid.org.',
    )
    biography = models.TextField(blank=True)
    reviewer_expertise = models.CharField(max_length=280, blank=True, help_text='Comma-separated peer review domains')
    # Not read any more. Roles are granted for a journal, see publishing/access_rules.py. These four stay for
    # one release, so that going back to the release before still works.
    is_editor = models.BooleanField(default=False)
    is_editor_in_chief = models.BooleanField(
        default=False,
        help_text='Journal Editor-in-Chief: oversees journal, assigns editors, handles appeals and COI transfers.',
    )
    is_reviewer = models.BooleanField(default=False)
    is_publisher = models.BooleanField(default=False)
    public_slug = models.SlugField(
        max_length=90,
        unique=True,
        null=True,
        blank=True,
        help_text='Address of the public profile page. Created the first time the profile can be public.',
    )
    public_profile_enabled = models.BooleanField(
        default=True,
        help_text='Show a public author page (and list it for search engines) once the author has a published article.',
    )
    named_on_certificates = models.BooleanField(
        default=True,
        help_text='Whether the public check page of a reviewer certificate shows the name of the reviewer.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['user__full_name', 'user__email']

    def __str__(self):
        return f'{self.user.full_name or self.user.email} ({self.affiliation or "Independent Researcher"})'


class Manuscript(models.Model):
    """Core submitted manuscript record with traceable lifecycle across all workflow stages."""

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        SUBMITTED = 'submitted', 'Submitted (Queued for Verification)'
        VERIFYING = 'verifying', 'Automated Verification Running'
        COMPLIANCE_REVISION = 'compliance_revision', 'Compliance Corrections Required'
        EDITORIAL_ASSESSMENT = 'editorial_assessment', 'Editorial Assessment Queue'
        UNDER_REVIEW = 'under_review', 'Under Peer Review'
        MINOR_REVISION = 'minor_revision', 'Minor Revision Requested'
        MAJOR_REVISION = 'major_revision', 'Major Revision Requested'
        ACCEPTED = 'accepted', 'Editorially Accepted'
        IN_PRODUCTION = 'in_production', 'Publisher Typesetting & Branding'
        PROOF_REVIEW = 'proof_review', 'Publisher Final Proof Preview'
        PUBLISHED = 'published', 'Officially Published'
        REJECTED = 'rejected', 'Rejected'
        WITHDRAWN = 'withdrawn', 'Withdrawn'
        RETRACTED = 'retracted', 'Retracted (Visible Notice)'

    # Before the editor has accepted or rejected the paper.
    UNDECIDED = (
        Status.DRAFT,
        Status.SUBMITTED,
        Status.VERIFYING,
        Status.COMPLIANCE_REVISION,
        Status.EDITORIAL_ASSESSMENT,
        Status.UNDER_REVIEW,
        Status.MINOR_REVISION,
        Status.MAJOR_REVISION,
    )
    # From acceptance on, when the production team works on the paper.
    PRODUCTION_STATUSES = (
        Status.ACCEPTED,
        Status.IN_PRODUCTION,
        Status.PROOF_REVIEW,
        Status.PUBLISHED,
        Status.RETRACTED,
    )

    class AIDisclosureType(models.TextChoices):
        NONE = 'none', 'No AI tools were used in preparing this manuscript'
        LANGUAGE_EDITING = 'language_editing', 'AI-assisted proofreading and grammar editing only'
        ANALYSIS_ASSIST = 'analysis_assist', 'AI-assisted coding, visualization, or literature triage (disclosed)'
        OTHER = 'other', 'Other AI assistance (detailed in disclosure statement)'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript_number = models.CharField(max_length=48, unique=True, editable=False)
    slug = models.SlugField(max_length=160, unique=True, blank=True)
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='manuscripts')
    template_version = models.ForeignKey(
        JournalAuthorTemplate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='manuscripts',
        help_text='Exact author template version against which this manuscript was submitted.',
    )
    submitting_author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        related_name='submitted_manuscripts',
        help_text='Empty only for a paper moved from the research desk whose author has no account.',
    )
    moved_from_research = models.BooleanField(
        default=False,
        editable=False,
        help_text='Sent to the research desk and moved here later. Its MovedSubmission row leads to the old record.',
    )
    assigned_editor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='edited_manuscripts',
    )
    article_type = models.CharField(max_length=64, default='Original Research')
    title = models.CharField(max_length=280)
    abstract = models.TextField()
    keywords = models.CharField(max_length=320, help_text='Comma-separated research keywords')
    cover_letter = models.TextField(blank=True, help_text='Optional cover letter to the handling editor.')
    suggested_reviewers = models.TextField(
        blank=True,
        help_text='Optional suggested independent peer reviewers (Name, Institution, Email).',
    )
    opposed_reviewers = models.TextField(
        blank=True,
        help_text='Optional reviewers to exclude due to conflict of interest (Name, Reason).',
    )
    funding_declaration = models.TextField(default='No external funding received.')
    coi_declaration = models.TextField(default='The authors declare no competing financial or personal interests.')
    ethical_approval_info = models.TextField(blank=True)
    data_availability_statement = models.TextField(blank=True)
    ai_use_disclosure_type = models.CharField(
        max_length=24,
        choices=AIDisclosureType.choices,
        default=AIDisclosureType.NONE,
    )
    ai_use_disclosure_details = models.TextField(blank=True)
    originality_confirmed = models.BooleanField(default=True)
    no_parallel_submission_confirmed = models.BooleanField(default=True)
    license_policy_confirmed = models.BooleanField(default=True)
    policy_version_accepted = models.CharField(max_length=24, default='v2.0')
    authors_locked = models.BooleanField(
        default=True,
        help_text='Once submitted, author list modifications require explicit editor approval.',
    )
    withdrawal_reason = models.TextField(blank=True)
    status = models.CharField(max_length=28, choices=Status.choices, default=Status.SUBMITTED)
    current_version_number = models.PositiveSmallIntegerField(default=1)
    submission_held = models.BooleanField(
        default=False,
        editable=False,
        help_text='The author has sent the paper, but the submission fee is open. Editors do not see it yet.',
    )
    set_fees_apply = models.BooleanField(
        default=True,
        editable=False,
        help_text='Off for papers sent before fee rules existed: nothing is charged for them automatically.',
    )
    submitted_at = models.DateTimeField(default=timezone.now)
    accepted_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        indexes = [
            models.Index(fields=['journal', 'status', '-updated_at'], name='pub_ms_jrnl_status_idx'),
            models.Index(fields=['submitting_author', '-updated_at'], name='pub_ms_author_upd_idx'),
            models.Index(fields=['status', '-submitted_at'], name='pub_ms_status_sub_idx'),
            models.Index(fields=['assigned_editor', 'status'], name='pub_ms_editor_status_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(submitting_author__isnull=False) | models.Q(moved_from_research=True),
                name='pub_ms_author_unless_moved',
            ),
        ]

    def _assign_unique_identifiers(self, attempt: int = 0) -> None:
        if not self.manuscript_number:
            year = timezone.now().year
            prefix = f'MHT-{self.journal.code}-{year}'
            seq = Manuscript.objects.filter(manuscript_number__startswith=prefix).count() + 1 + attempt
            candidate = f'{prefix}-{seq:04d}'
            while Manuscript.objects.filter(manuscript_number=candidate).exists():
                seq += 1
                candidate = f'{prefix}-{seq:04d}'
            if attempt >= 5:
                candidate = f'{prefix}-{uuid.uuid4().hex[:6].upper()}'
            self.manuscript_number = candidate
        if not self.slug:
            base = slugify(self.title)[:110] or self.manuscript_number.lower()
            candidate = base if attempt == 0 else f'{base[:100]}-{attempt + 1}'
            idx = 2 + attempt
            while Manuscript.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f'{base[:100]}-{idx}'
                idx += 1
            if attempt >= 5:
                candidate = f'{base[:100]}-{uuid.uuid4().hex[:6]}'
            self.slug = candidate

    def save(self, *args, **kwargs):
        # A moved paper was never written against a template of the journal.
        if not self.template_version_id and self.journal_id and not self.moved_from_research:
            active_tpl = self.journal.active_author_template
            if active_tpl:
                self.template_version = active_tpl

        had_number = bool(self.manuscript_number)
        had_slug = bool(self.slug)
        if not self._state.adding and had_number and had_slug:
            super().save(*args, **kwargs)
            return

        # Concurrency-safe savepoint retry loop prevents IntegrityError under simultaneous submissions
        for attempt in range(8):
            if not had_number:
                self.manuscript_number = ''
            if not had_slug:
                self.slug = ''
            self._assign_unique_identifiers(attempt=attempt)
            try:
                with transaction.atomic():
                    super().save(*args, **kwargs)
                return
            except IntegrityError:
                if attempt == 7:
                    raise

    @property
    def latest_version(self):
        cache = getattr(self, '_prefetched_objects_cache', {})
        if 'versions' in cache:
            versions = list(cache['versions'])
            if not versions:
                return None
            return max(versions, key=lambda v: v.version_number)
        return self.versions.order_by('-version_number').first()

    @property
    def latest_verification_report(self):
        ver = self.latest_version
        if not ver:
            return None
        cache = getattr(ver, '_prefetched_objects_cache', {})
        if 'verification_reports' in cache:
            reps = list(cache['verification_reports'])
            return max(reps, key=lambda r: r.created_at) if reps else None
        return ver.verification_reports.order_by('-created_at').first()

    @property
    def latest_ai_report(self):
        ver = self.latest_version
        if not ver:
            return None
        cache = getattr(ver, '_prefetched_objects_cache', {})
        if 'ai_reports' in cache:
            reps = list(cache['ai_reports'])
            return max(reps, key=lambda r: r.screened_at) if reps else None
        return ver.ai_reports.order_by('-screened_at').first()

    @property
    def latest_similarity_report(self):
        ver = self.latest_version
        if not ver:
            return None
        cache = getattr(ver, '_prefetched_objects_cache', {})
        if 'similarity_reports' in cache:
            reps = list(cache['similarity_reports'])
            return max(reps, key=lambda r: r.screened_at) if reps else None
        return ver.similarity_reports.order_by('-screened_at').first()

    def keyword_list(self) -> list[str]:
        return [k.strip() for k in (self.keywords or '').split(',') if k.strip()]

    @property
    def credited_authors(self) -> list:
        """The authors a reader sees: without people an editor-in-chief agreed did not write the paper."""
        return [author for author in self.authors.all() if author.denial_accepted_at is None]

    @property
    def has_open_authorship_question(self) -> bool:
        return self.authors.filter(denied_at__isnull=False, denial_accepted_at__isnull=True).exists()

    def __str__(self):
        return f'{self.manuscript_number} - {self.title}'


class ManuscriptAuthor(models.Model):
    """Structured author and affiliation record supporting multiple authors, multiple affiliations, and corresponding author."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript = models.ForeignKey(Manuscript, on_delete=models.CASCADE, related_name='authors')
    order = models.PositiveSmallIntegerField(default=1)
    full_name = models.CharField(max_length=160)
    department = models.CharField(max_length=180, blank=True)
    affiliation = models.CharField(max_length=220)
    city = models.CharField(max_length=100)
    country = models.CharField(max_length=100)
    email = models.EmailField(db_index=True)
    orcid = models.CharField(max_length=40, blank=True)
    credit_roles = models.CharField(
        max_length=260,
        blank=True,
        help_text='CRediT contributor taxonomy roles (e.g. Conceptualization, Methodology, Software, Writing - Original Draft).',
    )
    is_corresponding = models.BooleanField(default=False)
    publish_email = models.BooleanField(
        default=False,
        help_text='Spec v2: Only corresponding author emails are published publicly unless a co-author explicitly opts in.',
    )
    coauthor_confirmed = models.BooleanField(default=False)
    confirmation_token = models.UUIDField(default=uuid.uuid4, editable=False, db_index=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    denied_at = models.DateTimeField(
        null=True, blank=True, help_text='When the listed person said they are not an author of this paper.'
    )
    denial_accepted_at = models.DateTimeField(
        null=True, blank=True, help_text='When an editor-in-chief agreed. Until then it stays a conflict of interest.'
    )
    denial_accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )

    class Meta:
        ordering = ['order', 'full_name']
        indexes = [
            models.Index(fields=['manuscript', 'order'], name='pub_msauth_ms_order_idx'),
        ]

    @property
    def should_display_public_email(self) -> bool:
        if self.manuscript.moved_from_research:
            # The research desk never told authors that the contact address would be public.
            return self.publish_email
        return bool(self.is_corresponding or self.publish_email)

    def formatted_display(self) -> str:
        parts = [self.full_name]
        if self.department:
            parts.append(self.department)
        parts.extend([self.affiliation, self.city, self.country])
        suffix = f'Email: {self.email}'
        if self.is_corresponding:
            suffix += ' (Corresponding Author)'
        return f'{", ".join(p for p in parts if p)}, {suffix}'

    def __str__(self):
        return f'{self.full_name} ({self.affiliation})'


class ManuscriptVersion(models.Model):
    """Immutable uploaded manuscript file version linked to all verification and screening reports."""

    WITHHELD_FROM_EXPORT = frozenset({'extracted_text', 'extracted_structure', 'security_warnings_json'})
    WHY_WITHHELD = (
        'The text that the computer read from the file is left out, because the file itself is in the copy. Notes of '
        'the safety check of files are left out, because they would show how the check works.'
    )

    class FileFormat(models.TextChoices):
        DOCX = 'docx', 'Microsoft Word (.docx)'
        PDF = 'pdf', 'Portable Document Format (.pdf)'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript = models.ForeignKey(Manuscript, on_delete=models.CASCADE, related_name='versions')
    version_number = models.PositiveSmallIntegerField(default=1)
    template_version = models.ForeignKey(
        JournalAuthorTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='manuscript_versions',
    )
    manuscript_file = models.FileField(upload_to='publishing/manuscripts/originals/')
    anonymized_review_file = models.FileField(
        upload_to='publishing/manuscripts/anonymized/',
        blank=True,
        help_text='Anonymized copy used for double-blind peer review.',
    )
    clean_review_copy_name = models.CharField(
        max_length=200,
        blank=True,
        editable=False,
        help_text='The file that was cleaned of personal details. Another file in its place counts as not cleaned.',
    )
    tracked_changes_file = models.FileField(
        upload_to='publishing/manuscripts/tracked_changes/',
        blank=True,
        help_text='Optional tracked-changes / highlighted revision copy alongside the clean manuscript file.',
    )
    file_format = models.CharField(max_length=12, choices=FileFormat.choices, default=FileFormat.DOCX)
    file_sha256 = models.CharField(max_length=64, blank=True)
    extracted_text = models.TextField(blank=True)
    extracted_structure = models.JSONField(
        default=dict,
        blank=True,
        help_text='Parsed sections, paragraphs, tables, figures, and references preserved for branded publishing.',
    )
    author_revision_notes = models.TextField(blank=True)
    point_by_point_response = models.TextField(
        blank=True,
        help_text='Structured point-by-point response letter required on manuscript revisions.',
    )
    hidden_text_flagged = models.BooleanField(default=False)
    security_warnings_json = models.JSONField(default=list, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='uploaded_manuscript_versions',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('manuscript', 'version_number')
        ordering = ['-version_number']
        indexes = [
            models.Index(fields=['manuscript', '-version_number'], name='pub_msver_ms_num_idx'),
        ]

    @property
    def has_clean_review_copy(self) -> bool:
        return bool(self.anonymized_review_file) and self.anonymized_review_file.name == self.clean_review_copy_name

    def keep_review_copy(self, copy) -> None:
        """Attach a copy that was just cleaned. The caller saves the version."""
        self.anonymized_review_file.save(copy.name, copy, save=False)
        self.clean_review_copy_name = self.anonymized_review_file.name

    def compute_sha256(self) -> str:
        if not self.manuscript_file:
            return ''
        hasher = hashlib.sha256()
        self.manuscript_file.open('rb')
        try:
            for chunk in self.manuscript_file.chunks():
                hasher.update(chunk)
        finally:
            self.manuscript_file.close()
        return hasher.hexdigest()

    def __str__(self):
        return f'{self.manuscript.manuscript_number} v{self.version_number}'


class SupplementaryFile(models.Model):
    """Optional datasets, high-resolution figures, tables, ethics approvals, or appendices."""

    class FileCategory(models.TextChoices):
        DATASET = 'dataset', 'Dataset / Replication Package'
        FIGURE = 'figure', 'High-Resolution Figure'
        TABLE = 'table', 'Supplementary Table'
        APPENDIX = 'appendix', 'Research Appendix'
        ETHICS_DOC = 'ethics_doc', 'Ethical Approval / Consent Document'
        OTHER = 'other', 'Other Supplementary Material'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript = models.ForeignKey(Manuscript, on_delete=models.CASCADE, related_name='supplementary_files')
    version = models.ForeignKey(
        ManuscriptVersion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='supplementary_files',
    )
    category = models.CharField(max_length=20, choices=FileCategory.choices, default=FileCategory.APPENDIX)
    title = models.CharField(max_length=180)
    file = models.FileField(upload_to='publishing/manuscripts/supplementary/')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-uploaded_at']

    def __str__(self):
        return f'{self.title} ({self.get_category_display()})'


class VerificationReport(models.Model):
    """Stage 1 Automated Manuscript Template & Structure Verification Report linked to exact ManuscriptVersion."""

    class OverallStatus(models.TextChoices):
        PASSED = 'passed', 'Compliant (Ready for Screening)'
        WARNINGS = 'warnings', 'Compliant with Advisory Warnings'
        FAILED = 'failed', 'Formatting Corrections Required'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript_version = models.ForeignKey(
        ManuscriptVersion,
        on_delete=models.CASCADE,
        related_name='verification_reports',
    )
    template_version = models.ForeignKey(
        JournalAuthorTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verification_reports',
    )
    file_format_inspected = models.CharField(max_length=12, default='docx')
    compliance_score_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))
    check_coverage_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('100.00'),
        help_text='Percentage of configured rules that were technically checkable on this file format.',
    )
    overall_status = models.CharField(max_length=16, choices=OverallStatus.choices, default=OverallStatus.WARNINGS)
    passed_count = models.PositiveSmallIntegerField(default=0)
    failed_count = models.PositiveSmallIntegerField(default=0)
    blocking_failed_count = models.PositiveSmallIntegerField(default=0)
    warning_count = models.PositiveSmallIntegerField(default=0)
    not_verifiable_count = models.PositiveSmallIntegerField(default=0)
    checks_json = models.JSONField(default=list, blank=True)
    extracted_metadata_json = models.JSONField(default=dict, blank=True)
    summary_notes = models.TextField(blank=True)
    editorial_override_reason = models.TextField(
        blank=True,
        help_text='Written reason when an authorized editor overrides blocking formatting failures.',
    )
    overridden_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='overridden_verification_reports',
    )
    overridden_at = models.DateTimeField(null=True, blank=True)
    disclaimer = models.TextField(
        default=(
            'Formatting compliance measures structural adherence to the journal author template only. '
            'It is not evidence of scientific validity, originality, or peer-review acceptance.'
        )
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Verification {self.manuscript_version} ({self.compliance_score_pct}%)'


class AIDetectionReport(models.Model):
    """
    Stage 2 AI-Generated Content Screening Report.
    Never fabricates scores when provider credentials are missing; never auto-rejects manuscripts.
    """

    class ConnectionStatus(models.TextChoices):
        NOT_CONNECTED = 'not_connected', 'External Provider Not Connected'
        DISABLED = 'disabled', 'Disabled for Journal'
        SKIPPED = 'skipped', 'Skipped (Ineligible Type/Length)'
        UNSUPPORTED = 'unsupported', 'Unsupported Language/Format'
        COMPLETED = 'completed', 'Completed'
        MANUAL_REPORT = 'manual_report', 'Manual External Report Recorded'
        WAIVED = 'waived', 'Waived by Editor (Reason Recorded)'
        ERROR = 'error', 'Provider API Error'

    class EditorialClassification(models.TextChoices):
        PENDING = 'pending', 'Pending Editorial Review'
        NO_CONCERN = 'no_concern', 'Reviewed - No Integrity Concern'
        LANGUAGE_EDITING = 'language_editing', 'Acceptable AI-Assisted Proofreading / Language Editing'
        CLARIFICATION_REQUESTED = 'clarification_requested', 'Clarification Requested from Authors'
        UNDISCLOSED_AI_CONCERN = 'undisclosed_ai_concern', 'Potential Undisclosed AI Generation Flagged'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript_version = models.ForeignKey(
        ManuscriptVersion,
        on_delete=models.CASCADE,
        related_name='ai_reports',
    )
    provider_name = models.CharField(max_length=140, default='Unconfigured AI Screening Provider')
    detector_version = models.CharField(max_length=64, blank=True)
    connection_status = models.CharField(
        max_length=20,
        choices=ConnectionStatus.choices,
        default=ConnectionStatus.NOT_CONNECTED,
    )
    estimated_ai_score_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Null when provider is not connected. Never fabricated.',
    )
    threshold_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('35.00'))
    flagged_for_human_review = models.BooleanField(default=False)
    section_findings_json = models.JSONField(default=list, blank=True)
    status_message = models.TextField(blank=True)
    author_disclosure_snapshot = models.TextField(blank=True)
    content_sha256 = models.CharField(max_length=64, blank=True, db_index=True)
    estimated_cost_usd = models.DecimalField(max_digits=8, decimal_places=4, default=Decimal('0.0000'))
    waiver_reason = models.TextField(blank=True)
    editorial_classification = models.CharField(
        max_length=32,
        choices=EditorialClassification.choices,
        default=EditorialClassification.PENDING,
    )
    editorial_review_notes = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_ai_reports',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    screened_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-screened_at']

    def __str__(self):
        score = f'{self.estimated_ai_score_pct}%' if self.estimated_ai_score_pct is not None else self.connection_status
        return f'AI Screening {self.manuscript_version} ({score})'


class SimilarityReport(models.Model):
    """
    Stage 2 Plagiarism & Text Similarity Report.
    Explicitly distinguishes similarity from plagiarism and never fabricates similarity scores.
    """

    class ConnectionStatus(models.TextChoices):
        NOT_CONNECTED = 'not_connected', 'External Provider Not Connected'
        DISABLED = 'disabled', 'Disabled for Journal'
        SKIPPED = 'skipped', 'Skipped (Ineligible Type/Length)'
        UNSUPPORTED = 'unsupported', 'Unsupported Language/Format'
        COMPLETED = 'completed', 'Completed'
        MANUAL_REPORT = 'manual_report', 'Manual External Report Recorded'
        WAIVED = 'waived', 'Waived by Editor (Reason Recorded)'
        ERROR = 'error', 'Provider API Error'

    class EditorialAssessment(models.TextChoices):
        PENDING = 'pending', 'Pending Editorial Assessment'
        LEGITIMATE_OVERLAP = 'legitimate_overlap', 'Legitimate Overlap (References / Standard Terminology)'
        CITATION_FIX_NEEDED = 'citation_fix_needed', 'Minor Attribution / Quotation Correction Required'
        PLAGIARISM_CONCERN = 'plagiarism_concern', 'Substantial Plagiarism Concern Identified'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript_version = models.ForeignKey(
        ManuscriptVersion,
        on_delete=models.CASCADE,
        related_name='similarity_reports',
    )
    provider_name = models.CharField(max_length=140, default='Unconfigured Similarity Provider')
    connection_status = models.CharField(
        max_length=20,
        choices=ConnectionStatus.choices,
        default=ConnectionStatus.NOT_CONNECTED,
    )
    overall_similarity_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Null when provider is not connected. Never fabricated.',
    )
    threshold_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('20.00'))
    flagged_for_human_review = models.BooleanField(default=False)
    exclusions_config_json = models.JSONField(
        default=dict,
        blank=True,
        help_text='Configured exclusions applied (references, quotes, small matches, author preprints, no shared-repo indexing).',
    )
    matched_sources_json = models.JSONField(default=list, blank=True)
    matched_passages_json = models.JSONField(default=list, blank=True)
    status_message = models.TextField(blank=True)
    content_sha256 = models.CharField(max_length=64, blank=True, db_index=True)
    estimated_cost_usd = models.DecimalField(max_digits=8, decimal_places=4, default=Decimal('0.0000'))
    waiver_reason = models.TextField(blank=True)
    editorial_assessment = models.CharField(
        max_length=28,
        choices=EditorialAssessment.choices,
        default=EditorialAssessment.PENDING,
    )
    editorial_notes = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_similarity_reports',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    screened_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-screened_at']

    def __str__(self):
        score = f'{self.overall_similarity_pct}%' if self.overall_similarity_pct is not None else self.connection_status
        return f'Similarity {self.manuscript_version} ({score})'


class ResearchIntegrityCheck(models.Model):
    """Editorial research integrity & quality control record (Section 8 / Spec v2 3.6)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript = models.OneToOneField(
        Manuscript,
        on_delete=models.CASCADE,
        related_name='integrity_check',
    )
    references_inspected = models.BooleanField(default=False)
    methodology_inspected = models.BooleanField(default=False)
    ethics_consent_verified = models.BooleanField(default=False)
    data_availability_verified = models.BooleanField(default=False)
    funding_coi_verified = models.BooleanField(default=False)
    supplementary_materials_checked = models.BooleanField(default=False)
    clinical_trial_registry_verified = models.BooleanField(default=False)
    animal_ethics_verified = models.BooleanField(default=False)
    image_integrity_verified = models.BooleanField(default=False)
    flagged_concerns = models.TextField(blank=True)
    editorial_notes = models.TextField(blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='integrity_checks_performed',
    )
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def completed_checks_count(self) -> int:
        return sum(
            1
            for flag in (
                self.references_inspected,
                self.methodology_inspected,
                self.ethics_consent_verified,
                self.data_availability_verified,
                self.funding_coi_verified,
                self.supplementary_materials_checked,
                self.clinical_trial_registry_verified,
                self.animal_ethics_verified,
                self.image_integrity_verified,
            )
            if flag
        )

    def __str__(self):
        return f'Integrity Check for {self.manuscript.manuscript_number}'


class PeerReviewQuerySet(models.QuerySet):
    def open(self):
        """
        Reviews that are not finished or declined, of papers still waiting for a decision. Only these let the
        reviewer read the paper.
        """
        return self.filter(
            status__in=(PeerReview.Status.ASSIGNED, PeerReview.Status.ACCEPTED),
            manuscript__status__in=Manuscript.UNDECIDED,
        )


class PeerReview(models.Model):
    """Structured peer review assignment supporting single-blind, double-blind, and open review."""

    # The reviewer wrote these words, so the reviewer's own copy has them.
    SHOWN_IN_EXPORT = frozenset({'confidential_comments_to_editor'})

    class Status(models.TextChoices):
        ASSIGNED = 'assigned', 'Invited / Assigned'
        ACCEPTED = 'accepted', 'Invitation Accepted (In Progress)'
        COMPLETED = 'completed', 'Completed'
        DECLINED = 'declined', 'Declined'

    class Recommendation(models.TextChoices):
        PENDING = 'pending', 'Pending Recommendation'
        ACCEPT = 'accept', 'Accept'
        MINOR_REVISION = 'minor_revision', 'Minor Revision'
        MAJOR_REVISION = 'major_revision', 'Major Revision'
        REJECT = 'reject', 'Reject'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript = models.ForeignKey(Manuscript, on_delete=models.CASCADE, related_name='peer_reviews')
    manuscript_version = models.ForeignKey(
        ManuscriptVersion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='peer_reviews',
    )
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='publishing_reviews',
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_publishing_reviews',
    )
    round_number = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ASSIGNED)
    recommendation = models.CharField(max_length=20, choices=Recommendation.choices, default=Recommendation.PENDING)
    score_originality = models.PositiveSmallIntegerField(null=True, blank=True, help_text='1 to 5')
    score_methodology = models.PositiveSmallIntegerField(null=True, blank=True, help_text='1 to 5')
    score_clarity = models.PositiveSmallIntegerField(null=True, blank=True, help_text='1 to 5')
    score_significance = models.PositiveSmallIntegerField(null=True, blank=True, help_text='1 to 5')
    comments_to_author = models.TextField(blank=True)
    confidential_comments_to_editor = models.TextField(blank=True)
    coi_confirmed_none = models.BooleanField(default=True)
    coi_declaration_text = models.TextField(blank=True)
    used_reading_help = models.BooleanField(
        default=False, help_text='The reviewer says so. The editor sees it, the author does not.'
    )
    accepted_at = models.DateTimeField(null=True, blank=True)
    declined_reason = models.TextField(blank=True)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    assigned_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    objects = PeerReviewQuerySet.as_manager()

    class Meta:
        unique_together = ('manuscript', 'reviewer', 'round_number')
        ordering = ['-assigned_at']
        indexes = [
            models.Index(fields=['reviewer', 'status', '-assigned_at'], name='pub_rev_reviewer_status_idx'),
            models.Index(fields=['manuscript', 'status'], name='pub_rev_ms_status_idx'),
        ]

    @property
    def is_open(self) -> bool:
        """The same rule as ``objects.open()``."""
        return (
            self.status in {self.Status.ASSIGNED, self.Status.ACCEPTED}
            and self.manuscript.status in Manuscript.UNDECIDED
        )

    @property
    def is_overdue(self) -> bool:
        return bool(
            self.is_open
            and self.due_date
            and self.due_date < timezone.now().date()
        )

    def __str__(self):
        return f'{self.manuscript.manuscript_number} Review by {self.reviewer} (R{self.round_number})'


class EditorialDecisionQuerySet(models.QuerySet):
    def final(self):
        """Decisions that end the review of a paper."""
        Decision = EditorialDecisionRecord.Decision
        return self.filter(decision__in=(Decision.ACCEPT, Decision.REJECT, Decision.DESK_REJECT))


class EditorialDecisionRecord(models.Model):
    """Immutable audit record of every editorial decision made on a manuscript."""

    class Decision(models.TextChoices):
        SEND_TO_REVIEW = 'send_to_review', 'Advance to Peer Review'
        RETURN_COMPLIANCE = 'return_compliance', 'Return to Author for Compliance Corrections'
        DESK_REJECT = 'desk_reject', 'Desk Reject (Without Peer Review)'
        ACCEPT = 'accept', 'Accept for Publication'
        MINOR_REVISION = 'minor_revision', 'Minor Revision Required'
        MAJOR_REVISION = 'major_revision', 'Major Revision Required'
        REJECT = 'reject', 'Reject Manuscript'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript = models.ForeignKey(Manuscript, on_delete=models.CASCADE, related_name='editorial_decisions')
    manuscript_version = models.ForeignKey(
        ManuscriptVersion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='editorial_decisions',
    )
    editor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='publishing_editorial_decisions',
    )
    round_number = models.PositiveSmallIntegerField(default=1)
    decision = models.CharField(max_length=24, choices=Decision.choices)
    decision_letter = models.TextField(help_text='Formal feedback sent to the submitting author.')
    internal_notes = models.TextField(blank=True)
    review_exception_reason = models.TextField(
        blank=True,
        editable=False,
        help_text='Why the editor-in-chief accepted the paper with fewer reviews than the journal asks for.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = EditorialDecisionQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('Editorial decisions are immutable audit records and cannot be edited.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Editorial decisions are immutable audit records and cannot be deleted.')

    def __str__(self):
        return f'{self.manuscript.manuscript_number}: {self.get_decision_display()}'


class PublicationRecordQuerySet(models.QuerySet):
    def public(self):
        """
        The articles a visitor may see, for every page, file, list and API. Switching a journal off hides its articles.
        A journal that takes no new papers, or whose division goes back to draft, keeps them: DOIs are permanent.
        """
        return self.filter(is_published=True, journal__is_active=True)


class PublicationRecord(models.Model):
    """
    Official Publisher Record (Sections 10, 11 & 15).
    Holds the generated officially branded PDF, editable preserved source representation,
    volume/issue/article metadata, honest DOI status, and version/correction/retraction history.
    """

    class DOIStatus(models.TextChoices):
        NOT_ASSIGNED = 'not_assigned', 'Not Assigned'
        RESERVED = 'reserved', 'Reserved (Awaiting Release & Deposit)'
        PENDING_REGISTRATION = 'pending_registration', 'Pending Registration'
        SUBMITTED = 'submitted', 'Submitted to Crossref (Awaiting Confirmation)'
        REGISTERED = 'registered', 'Registered'
        FAILED = 'failed', 'Registration Failed'

    class AuthorProofStatus(models.TextChoices):
        NOT_SENT = 'not_sent', 'Not Sent to Author'
        PENDING_AUTHOR = 'pending_author', 'Awaiting Author Proof Inspection'
        CORRECTIONS_REQUESTED = 'corrections_requested', 'Author Proof Corrections Requested'
        APPROVED = 'approved', 'Author Proof Approved'
        WAIVED = 'waived', 'Author Proof Waived (Reason Recorded)'

    class NoticeType(models.TextChoices):
        NONE = 'none', 'Active Official Publication'
        CORRECTION = 'correction', 'Published Correction / Erratum'
        RETRACTION = 'retraction', 'Formal Retraction Notice'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript = models.OneToOneField(
        Manuscript,
        on_delete=models.PROTECT,
        related_name='publication_record',
    )
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='publications')
    brand_template = models.ForeignKey(
        PublisherBrandTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='publications',
    )
    article_number = models.CharField(max_length=40, unique=True)
    volume = models.CharField(max_length=20, default='1')
    issue = models.CharField(max_length=20, default='1')
    page_range = models.CharField(max_length=32, blank=True, default='1-12')
    publication_date = models.DateField(null=True, blank=True)
    doi = models.CharField(
        max_length=140,
        blank=True,
        help_text='Reserved under our real prefix before render, or confirmed registered DOI. Never fabricated.',
    )
    doi_status = models.CharField(max_length=24, choices=DOIStatus.choices, default=DOIStatus.PENDING_REGISTRATION)
    doi_registration_log = models.JSONField(default=dict, blank=True)
    source_representation_json = models.JSONField(
        default=dict,
        blank=True,
        help_text='Preserved structured scientific content retained for future corrections or errata.',
    )
    production_edit_log_json = models.JSONField(
        default=list,
        blank=True,
        help_text='Append-only log of manual production edits made during typesetting.',
    )
    parity_check_json = models.JSONField(
        default=dict,
        blank=True,
        help_text='Automated source-vs-output comparison (sections, equations, tables, figures, references) supporting human proofing.',
    )
    preview_pdf_file = models.FileField(upload_to='publishing/publications/previews/', blank=True)
    final_pdf_file = models.FileField(upload_to='publishing/publications/final/', blank=True)
    author_proof_status = models.CharField(
        max_length=28,
        choices=AuthorProofStatus.choices,
        default=AuthorProofStatus.NOT_SENT,
    )
    author_proof_deadline = models.DateField(null=True, blank=True)
    author_proof_notes = models.TextField(blank=True)
    author_proof_requires_editor = models.BooleanField(default=False)
    author_proof_responded_at = models.DateTimeField(null=True, blank=True)
    author_proof_waiver_reason = models.TextField(blank=True)
    proof_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_publications',
    )
    proof_approved_at = models.DateTimeField(null=True, blank=True)
    is_published = models.BooleanField(default=False)
    download_count = models.PositiveIntegerField(default=0)
    version_number = models.PositiveSmallIntegerField(default=1)
    notice_type = models.CharField(max_length=16, choices=NoticeType.choices, default=NoticeType.NONE)
    notice_text = models.TextField(blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = PublicationRecordQuerySet.as_manager()

    class Meta:
        ordering = ['-publication_date', '-published_at']
        indexes = [
            models.Index(fields=['is_published', '-publication_date', '-published_at'], name='pub_rec_pub_date_idx'),
            models.Index(fields=['journal', 'is_published', '-publication_date'], name='pub_rec_jrnl_pub_idx'),
            models.Index(fields=['doi'], name='pub_rec_doi_idx'),
        ]

    @classmethod
    def get_or_create_for_manuscript(cls, manuscript: Manuscript) -> tuple['PublicationRecord', bool]:
        """Concurrency-safe allocation of PublicationRecord with unique article_number."""
        existing = cls.objects.filter(manuscript=manuscript).first()
        if existing is not None:
            return existing, False

        year = timezone.now().year
        for attempt in range(8):
            seq = cls.objects.filter(article_number__startswith=f'e{year}').count() + 1 + attempt
            candidate = f'e{year}{seq:04d}'
            while cls.objects.filter(article_number=candidate).exists():
                seq += 1
                candidate = f'e{year}{seq:04d}'
            if attempt >= 5:
                candidate = f'e{year}{uuid.uuid4().hex[:6].upper()}'
            try:
                with transaction.atomic():
                    return cls.objects.get_or_create(
                        manuscript=manuscript,
                        defaults={
                            'journal': manuscript.journal,
                            'brand_template': manuscript.journal.active_brand_template,
                            'article_number': candidate,
                            'publication_date': timezone.now().date(),
                        },
                    )
            except IntegrityError:
                existing = cls.objects.filter(manuscript=manuscript).first()
                if existing is not None:
                    return existing, False
                if attempt == 7:
                    raise
        raise RuntimeError('Unable to allocate unique publication article number.')

    def save(self, *args, **kwargs):
        """However a paper is published, an open publication fee stops it here. Published papers stay public."""
        update_fields = kwargs.get('update_fields')
        if self.is_published and (update_fields is None or 'is_published' in update_fields):
            if not PublicationRecord.objects.filter(pk=self.pk, is_published=True).exists():
                from publishing.services.fees import require_no_publication_hold

                require_no_publication_hold(self.manuscript)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('publishing:article_detail', kwargs={'slug': self.manuscript.slug})

    @property
    def is_public(self) -> bool:
        """The same rule as ``public``. Fetch ``journal`` with lists."""
        return self.is_published and self.journal.is_active

    @property
    def display_doi(self) -> str:
        if self.doi_status == self.DOIStatus.REGISTERED and self.doi:
            return self.doi
        if self.doi_status == self.DOIStatus.RESERVED and self.doi:
            return f'{self.doi} (Reserved)'
        if self.doi_status == self.DOIStatus.SUBMITTED and self.doi:
            return f'{self.doi} (Awaiting Crossref Confirmation)'
        if self.doi_status == self.DOIStatus.NOT_ASSIGNED:
            return 'Not assigned'
        return 'Pending Registration'

    @property
    def doi_url(self) -> str:
        """Crossref's display guidelines: show registered DOIs as full https://doi.org/ links."""
        if self.doi_status == self.DOIStatus.REGISTERED and self.doi:
            return f'https://doi.org/{self.doi}'
        return ''

    @property
    def has_only_old_pdf(self) -> bool:
        """A moved paper whose PDF is a link on the old record. The journal has no file it could typeset."""
        return (
            self.manuscript.moved_from_research
            and not self.final_pdf_file
            and not self.preview_pdf_file
            and self.manuscript.latest_version is None
        )

    def citation_text(self) -> str:
        authors = ', '.join(a.full_name for a in self.manuscript.credited_authors) or str(self.manuscript.submitting_author or '')
        year = self.publication_date.year if self.publication_date else timezone.now().year
        doi_part = f' https://doi.org/{self.doi}' if (self.doi_status == self.DOIStatus.REGISTERED and self.doi) else ''
        return (
            f'{authors} ({year}). {self.manuscript.title}. {self.journal.title}, '
            f'Vol. {self.volume}, Issue {self.issue}, pp. {self.page_range or self.article_number}.{doi_part}'
        )

    def __str__(self):
        return f'{self.article_number} - {self.manuscript.title}'


class MovedSubmission(models.Model):
    """
    One paper moved from the research desk into a journal. The old record stays as it was, and its addresses lead here.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript = models.OneToOneField(Manuscript, on_delete=models.PROTECT, related_name='moved_record')
    submission = models.OneToOneField('research.ManuscriptSubmission', on_delete=models.PROTECT, related_name='moved_to')
    moved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    moved_at = models.DateTimeField(default=timezone.now)
    fingerprint = models.JSONField(
        default=dict, help_text='A checksum for each kind of record after the move. The move can be undone while they still match.'
    )

    class Meta:
        ordering = ['-moved_at']

    def __str__(self):
        return f'{self.submission.submission_code} moved to {self.manuscript.manuscript_number}'


class PublicationPicture(models.Model):
    """A picture of an article for its public page. Made from the approved Word file, see ``services/pictures.py``."""

    publication = models.ForeignKey(PublicationRecord, on_delete=models.CASCADE, related_name='pictures')
    number = models.PositiveSmallIntegerField(help_text='Its place among the pictures of the article, starting at 1.')
    file = models.FileField(upload_to='publishing/publications/pictures/')
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()

    class Meta:
        ordering = ['number']
        constraints = [models.UniqueConstraint(fields=['publication', 'number'], name='one_picture_per_number')]

    def __str__(self):
        return f'{self.publication.article_number}, picture {self.number}'


class PublicationVersionHistory(models.Model):
    """Immutable archival snapshot of every released publication version, correction, or retraction (Spec v2 3.9)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    publication = models.ForeignKey(PublicationRecord, on_delete=models.CASCADE, related_name='version_history')
    version_number = models.PositiveSmallIntegerField()
    notice_type = models.CharField(
        max_length=16,
        choices=PublicationRecord.NoticeType.choices,
        default=PublicationRecord.NoticeType.NONE,
    )
    notice_text = models.TextField(blank=True)
    archived_pdf_name = models.CharField(max_length=260, blank=True)
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='archived_publication_versions',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-version_number', '-created_at']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('Publication version history snapshots are immutable and cannot be edited.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Publication version history snapshots are immutable and cannot be deleted.')

    def __str__(self):
        return f'{self.publication.article_number} v{self.version_number} ({self.notice_type})'


class ManuscriptStateTransition(models.Model):
    """Immutable append-only state machine transition audit record (Spec v2 Section 2)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript = models.ForeignKey(Manuscript, on_delete=models.CASCADE, related_name='state_transitions')
    manuscript_version = models.ForeignKey(
        ManuscriptVersion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='state_transitions',
    )
    from_status = models.CharField(max_length=28)
    to_status = models.CharField(max_length=28)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='manuscript_state_transitions',
    )
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['manuscript', '-created_at'], name='pub_trans_ms_created_idx'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('State transitions are immutable audit records.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('State transitions are immutable audit records.')

    def __str__(self):
        return f'{self.manuscript.manuscript_number}: {self.from_status} -> {self.to_status}'


class ManuscriptAppeal(models.Model):
    """Formal author appeal or complaint handled by Editor-in-Chief or non-conflicted editor (Spec v2 2 & 3.7)."""

    class Status(models.TextChoices):
        OPEN = 'open', 'Submitted / Pending Review'
        UPHELD_REJECTION = 'upheld_rejection', 'Original Decision Upheld'
        REOPENED_ASSESSMENT = 'reopened_assessment', 'Reopened for Editorial Assessment'
        REOPENED_REVIEW = 'reopened_review', 'Reopened for Independent Peer Review'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript = models.ForeignKey(Manuscript, on_delete=models.CASCADE, related_name='appeals')
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='submitted_publishing_appeals',
    )
    grounds = models.TextField(help_text='Detailed scientific or procedural grounds for the appeal.')
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.OPEN)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='handled_publishing_appeals',
    )
    resolution_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Appeal for {self.manuscript.manuscript_number} ({self.get_status_display()})'


class IntegrityAllegationCase(models.Model):
    """COPE-aligned research integrity allegation case management (Spec v2 3.6)."""

    class Category(models.TextChoices):
        PLAGIARISM = 'plagiarism', 'Plagiarism / Redundant Publication'
        IMAGE_CONCERN = 'image_concern', 'Image Manipulation / Duplication Concern'
        AUTHORSHIP = 'authorship', 'Authorship Dispute'
        ETHICS_CONSENT = 'ethics_consent', 'Human / Animal Ethics or Consent Concern'
        TRIAL_REGISTRATION = 'trial_registration', 'Clinical Trial Registration Discrepancy'
        HIDDEN_PROMPT = 'hidden_prompt', 'Hidden Text / AI Prompt-Injection Attempt'
        DATA_FABRICATION = 'data_fabrication', 'Data Fabrication / Falsification Concern'
        OTHER = 'other', 'Other Research Integrity Concern'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open (Initial Triage)'
        UNDER_INVESTIGATION = 'under_investigation', 'Under COPE Investigation'
        AUTHOR_RESPONSE = 'author_response', 'Author Explanation Requested'
        RESOLVED_CLEARED = 'resolved_cleared', 'Resolved - No Misconduct Found'
        RESOLVED_CORRECTION = 'resolved_correction', 'Resolved - Correction Issued'
        RESOLVED_RETRACTION = 'resolved_retraction', 'Resolved - Retraction Issued'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    case_number = models.CharField(max_length=40, unique=True, editable=False)
    manuscript = models.ForeignKey(Manuscript, on_delete=models.CASCADE, related_name='allegation_cases')
    category = models.CharField(max_length=28, choices=Category.choices, default=Category.OTHER)
    status = models.CharField(max_length=28, choices=Status.choices, default=Status.OPEN)
    summary = models.TextField()
    outcome_notes = models.TextField(blank=True)
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='opened_integrity_cases',
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_integrity_cases',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.case_number:
            year = timezone.now().year
            self.case_number = f'COPE-{year}-{uuid.uuid4().hex[:6].upper()}'
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.case_number} ({self.manuscript.manuscript_number})'


class PublishingFeeInvoice(models.Model):
    """
    Optional submission/APC billing, waiver, and refund ledger (Spec v2 3.13).
    STRICTLY hidden from peer reviewers and handling editors so payment never influences acceptance.
    """

    class FeeType(models.TextChoices):
        SUBMISSION = 'submission', 'Submission Fee'
        PUBLICATION_APC = 'publication_apc', 'Article Processing Charge (APC)'

    class Status(models.TextChoices):
        UNPAID = 'unpaid', 'Unpaid'
        PAID = 'paid', 'Paid (Verified)'
        WAIVED = 'waived', 'Waived'
        REFUNDED = 'refunded', 'Refunded'
        VOID = 'void', 'Cancelled'

    # An invoice that no longer counts, so a new one may take its place.
    CLOSED_STATUSES = (Status.REFUNDED, Status.VOID)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invoice_number = models.CharField(max_length=40, unique=True, editable=False)
    manuscript = models.ForeignKey(Manuscript, on_delete=models.CASCADE, related_name='fee_invoices')
    fee_type = models.CharField(max_length=24, choices=FeeType.choices, default=FeeType.PUBLICATION_APC)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    currency = models.CharField(max_length=8, default='USD')
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.UNPAID)
    waiver_reason = models.TextField(blank=True)
    refund_reason = models.TextField(blank=True)
    external_reference = models.CharField(max_length=120, blank=True, db_index=True)
    paystack_reference = models.CharField(
        max_length=100,
        blank=True,
        db_index=True,
        help_text='Reference of the most recent Paystack checkout started by the author for this invoice.',
    )
    fee_rule = models.ForeignKey(
        'payments.FeeRule', on_delete=models.PROTECT, null=True, blank=True, editable=False, related_name='invoices'
    )
    charge_key = models.CharField(
        max_length=80,
        unique=True,
        null=True,
        blank=True,
        editable=False,
        help_text='Makes a second invoice for the same fee impossible. Empty on invoices from before fee rules.',
    )
    charged_amount = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True, editable=False,
        help_text='The amount when the fee was charged, before any discount or waiver.',
    )
    paid_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, editable=False)
    paid_currency = models.CharField(max_length=8, blank=True, editable=False)
    exchange_rate = models.DecimalField(
        max_digits=18, decimal_places=8, null=True, blank=True, editable=False,
        help_text='Units of the paid currency for one unit of the invoice currency, as used for this payment.',
    )
    webhook_event_id = models.CharField(max_length=140, blank=True, unique=True, null=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def is_payable(self) -> bool:
        return self.status == self.Status.UNPAID and self.amount > Decimal('0.00')

    @property
    def is_settled(self) -> bool:
        return self.status in (self.Status.PAID, self.Status.WAIVED)

    def save(self, *args, **kwargs):
        if not self.invoice_number:
            year = timezone.now().year
            self.invoice_number = f'PUB-INV-{year}-{uuid.uuid4().hex[:6].upper()}'
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.invoice_number} ({self.amount} {self.currency} - {self.status})'


class PublishingNotification(models.Model):
    """Recorded notification & email dispatch log across the entire publishing lifecycle (Section 14)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='publishing_notifications',
    )
    manuscript = models.ForeignKey(
        Manuscript,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notifications',
    )
    event_type = models.CharField(max_length=64)
    subject = models.CharField(max_length=220)
    body = models.TextField()
    email_sent = models.BooleanField(default=False)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['recipient', 'is_read', '-created_at'], name='pub_notif_rcpt_read_idx'),
        ]

    def __str__(self):
        return f'{self.event_type} -> {self.recipient.email}'


class ReviewerCertificate(models.Model):
    """
    A journal thanks one person for the reviews of one year.

    It never leads to a paper: there is no link to a review here, only a number that is rounded down for small
    journals. The rules are in ``publishing/services/reviewer_certificates.py``.
    """

    class Status(models.TextChoices):
        VALID = 'valid', 'Valid'
        REVOKED = 'revoked', 'Revoked'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    certificate_number = models.CharField(
        max_length=48, unique=True, editable=False, default=new_reviewer_number
    )
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='reviewer_certificates')
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='reviewer_certificates'
    )
    year = models.PositiveSmallIntegerField(help_text='The year in which the journal decided on the papers.')
    review_count = models.PositiveSmallIntegerField(help_text='The person completed at least this many reviews.')
    # As printed, also when an account or a journal changes later.
    reviewer_name = models.CharField(max_length=180, blank=True, help_text='Empty once the account was erased.')
    journal_title = models.CharField(max_length=220)
    publisher_name = models.CharField(max_length=180)
    chief_name = models.CharField(max_length=180, blank=True, help_text='The editor-in-chief on the day of issue.')

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.VALID)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')
    issued_at = models.DateTimeField(default=timezone.now)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.TextField(
        blank=True, help_text='For the reviewer and the people who issue certificates. The check page does not show it.'
    )

    class Meta:
        ordering = ['-year', 'journal_title', 'reviewer_name']
        constraints = [
            models.UniqueConstraint(
                fields=['journal', 'reviewer', 'year'], condition=models.Q(status='valid'), name='pub_rev_cert_one_valid'
            ),
        ]
        indexes = [models.Index(fields=['journal', '-year'], name='pub_rev_cert_journal_idx')]

    @property
    def can_be_printed(self) -> bool:
        return self.status == self.Status.VALID and bool(self.reviewer_name)

    def get_check_url(self) -> str:
        return reverse('publishing:verify_certificate_detail', args=[self.certificate_number])

    def __str__(self):
        return f'{self.certificate_number} ({self.journal_title}, {self.year})'


class ReviewerCertificateBatch(CertificateBatchBase):
    """Certificates of one journal and one year, issued to one or many reviewers in one go."""

    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+')
    year = models.PositiveSmallIntegerField()

    class Meta(CertificateBatchBase.Meta):
        verbose_name_plural = 'reviewer certificate batches'

    def __str__(self):
        return f'{self.journal.code} {self.year}, {self.created_at:%Y-%m-%d %H:%M}'


class ReviewerCertificateBatchItem(CertificateBatchItemBase):
    batch = models.ForeignKey(ReviewerCertificateBatch, on_delete=models.CASCADE, related_name='items')
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    certificate = models.OneToOneField(
        ReviewerCertificate, on_delete=models.SET_NULL, null=True, blank=True, related_name='batch_item'
    )

    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch', 'reviewer'], name='pub_rev_cert_batch_once')]


class ReviewerCertificateCheck(models.Model):
    """Somebody looked up a number on the public check page."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    certificate = models.ForeignKey(
        ReviewerCertificate, on_delete=models.CASCADE, null=True, blank=True, related_name='checks'
    )
    queried_number = models.CharField(max_length=64, db_index=True)
    result_status = models.CharField(max_length=24)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    checked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-checked_at']

    def __str__(self):
        return f'{self.queried_number}: {self.result_status}'


class ReadingHelpConsent(models.Model):
    """
    An author agreed that reviewers of this paper may use the reading help. No row means no.

    A table of its own: an old copy of the paper that is saved late must not bring back an agreement that was taken
    back, and the pages of editors that show every field of a paper must not show this.
    """

    WITHHELD_FROM_EXPORT = frozenset()
    WHY_WITHHELD = (
        'If a reviewer asks for reading help, the answer belongs to the confidential review and is left out. '
        'This sentence is always here, so it does not tell whether anybody asked.'
    )

    manuscript = models.OneToOneField(Manuscript, on_delete=models.CASCADE, related_name='reading_help_consent')
    given_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    given_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f'Agreement for {self.manuscript_id}'


class ReadingHelp(models.Model):
    """One answer of Gemini about one version of a paper, for every reviewer of that version who asks."""

    class State(models.TextChoices):
        WAITING = 'waiting', 'Waiting'
        SENDING = 'sending', 'Being read'
        READY = 'ready', 'Ready'
        REFUSED = 'refused', 'This copy may not be sent'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    manuscript_version = models.ForeignKey(ManuscriptVersion, on_delete=models.CASCADE, related_name='reading_help')
    state = models.CharField(max_length=8, choices=State.choices, default=State.WAITING)
    answer = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        verbose_name_plural = 'reading help'
        constraints = [
            # Two presses at once make one call.
            models.UniqueConstraint(
                fields=['manuscript_version'], condition=~models.Q(state='failed'), name='pub_one_reading_help',
            ),
        ]

    def __str__(self):
        return f'Reading help {self.pk}'


class ReadingHelpRequest(models.Model):
    """A reviewer pressed the button. They never learn whether somebody else did too."""

    WITHHELD_FROM_EXPORT = frozenset({'help'})
    WHY_WITHHELD = 'The answer is left out, because it was made from the unpublished paper of somebody else.'

    review = models.ForeignKey(PeerReview, on_delete=models.CASCADE, related_name='reading_help_requests')
    # Empty when the answer was deleted. The request still counts for the limit of the day.
    help = models.ForeignKey(ReadingHelp, on_delete=models.SET_NULL, null=True, related_name='requests')
    asked_at = models.DateTimeField(default=timezone.now, db_index=True)
    show_from = models.DateTimeField(help_text='An answer that was already there is not shown at once.')

    class Meta:
        ordering = ['-asked_at']

    def __str__(self):
        return f'Request {self.pk}'


class ReadingHelpUse(models.Model):
    """How much a journal used in one month: for the limit and the costs. It names no paper and no reviewer."""

    journal = models.ForeignKey(Journal, on_delete=models.CASCADE, related_name='reading_help_use')
    month = models.DateField(help_text='The first day of the month.')
    calls = models.PositiveIntegerField(default=0)
    tokens_sent = models.PositiveBigIntegerField(default=0)
    tokens_received = models.PositiveBigIntegerField(default=0)

    class Meta:
        verbose_name_plural = 'use of reading help'
        ordering = ['-month', 'journal__title']
        constraints = [models.UniqueConstraint(fields=['journal', 'month'], name='pub_reading_help_use_month')]

    def __str__(self):
        return f'{self.journal.code} {self.month:%Y-%m}'
