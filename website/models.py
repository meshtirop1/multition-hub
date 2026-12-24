from django.conf import settings
from django.db import models
from django.urls import reverse

from divisions.visibility import DivisionRecordQuerySet


class PublishedQuerySet(DivisionRecordQuerySet):
    def public(self):
        return self.in_public_division().filter(is_published=True)


class Product(models.Model):
    """
    Public product specification following Sections 4.3, 7.2 and 7.3.
    Enforces accurate maturity labeling ("Evidence before claims").
    """

    class MaturityStage(models.TextChoices):
        CONCEPT = 'concept', 'Concept / Research Direction'
        RESEARCH_PROTOTYPE = 'research_prototype', 'Research Prototype'
        INTERNAL_VALIDATION = 'internal_validation', 'Internal Validation'
        EXTERNAL_VALIDATION = 'external_validation', 'External Validation'
        PILOT = 'pilot', 'Controlled Pilot'
        AUTHORIZED = 'authorized', 'Authorized Deployment'

    division = models.ForeignKey(
        'divisions.Division',
        on_delete=models.PROTECT,
        related_name='products',
    )
    slug = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=120)
    tagline = models.CharField(max_length=240)
    technology_area = models.CharField(max_length=120)
    maturity_stage = models.CharField(
        max_length=32,
        choices=MaturityStage.choices,
        default=MaturityStage.CONCEPT,
    )
    claim_boundary = models.CharField(
        max_length=255,
        default='Proposed research direction only; not clinically validated or approved for diagnostic use.',
    )

    # Standard Product Specification fields (Section 4.3 & 7.2)
    problem_statement = models.TextField()
    intended_users = models.TextField()
    intended_use = models.TextField()
    explicit_exclusions = models.TextField()
    inputs_spec = models.TextField()
    processing_summary = models.TextField()
    outputs_spec = models.TextField()
    human_oversight = models.TextField()
    evidence_summary = models.TextField()
    known_limitations = models.TextField()
    privacy_security_summary = models.TextField()
    regulatory_status = models.TextField()

    is_featured = models.BooleanField(default=False)
    is_published = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=10)
    updated_at = models.DateTimeField(auto_now=True)

    objects = PublishedQuerySet.as_manager()

    class Meta:
        ordering = ['display_order', 'name']

    def __str__(self):
        return f'{self.name} ({self.get_maturity_stage_display()})'

    def get_absolute_url(self):
        return reverse('website:product_detail', kwargs={'slug': self.slug})


class NewsArticle(models.Model):
    """Editorial announcements, research summaries, and publication highlights."""

    class Category(models.TextChoices):
        ANNOUNCEMENT = 'announcement', 'Company Announcement'
        RESEARCH = 'research', 'Research Summary'
        EVENT = 'event', 'Event / Conference'
        GOVERNANCE = 'governance', 'Governance & Safety'

    division = models.ForeignKey(
        'divisions.Division',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_index=False,  # The indexes below start with this column.
        related_name='news_articles',
        help_text='Leave empty for news about the whole Multition group.',
    )
    slug = models.SlugField(max_length=120, unique=True)
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=24, choices=Category.choices, default=Category.ANNOUNCEMENT)
    summary = models.TextField(max_length=400)
    body = models.TextField()
    author_name = models.CharField(max_length=120, default='Multition Health Tech Editorial')
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_articles',
    )
    published_at = models.DateField()
    is_published = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = PublishedQuerySet.as_manager()

    class Meta:
        ordering = ['-published_at', '-created_at']
        indexes = [
            models.Index(fields=['division', 'is_published', '-published_at'], name='website_news_division_idx'),
        ]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse('website:insight_detail', kwargs={'slug': self.slug})


class CareerRole(models.Model):
    """Open positions or expressions of interest listed on the Careers page."""

    class EmploymentType(models.TextChoices):
        FULL_TIME = 'full_time', 'Full-time'
        PART_TIME = 'part_time', 'Part-time'
        CONTRACT = 'contract', 'Contract / Advisory'
        INTERNSHIP = 'internship', 'Research Internship'

    slug = models.SlugField(max_length=120, unique=True)
    title = models.CharField(max_length=150)
    department = models.CharField(max_length=100)
    location = models.CharField(max_length=120, default='Nairobi, Kenya (Hybrid / Remote)')
    employment_type = models.CharField(
        max_length=24,
        choices=EmploymentType.choices,
        default=EmploymentType.FULL_TIME,
    )
    summary = models.TextField()
    responsibilities = models.TextField()
    requirements = models.TextField()
    is_open = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.title} ({self.department})'

    def get_absolute_url(self):
        return reverse('website:career_detail', kwargs={'slug': self.slug})


class Inquiry(models.Model):
    """Validated public submissions from Contact, Partnership, Pilot and Career forms."""

    class InquiryType(models.TextChoices):
        GENERAL = 'general', 'General Inquiry'
        PARTNERSHIP = 'partnership', 'Institutional Partnership'
        PILOT = 'pilot', 'Product Pilot / Research Discussion'
        RESEARCH = 'research', 'Academic / Clinical Research Collaboration'
        CAREERS = 'careers', 'Career / Expression of Interest'
        PRIVACY = 'privacy', 'Data Protection & Legal'

    class Status(models.TextChoices):
        NEW = 'new', 'New'
        TRIAGED = 'triaged', 'Under Review'
        RESPONDED = 'responded', 'Responded'
        ARCHIVED = 'archived', 'Archived'

    division = models.ForeignKey(
        'divisions.Division',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_index=False,  # The indexes below start with this column.
        related_name='inquiries',
        help_text='Empty when the message is for the whole group. Filled in from the product when one is chosen.',
    )
    inquiry_type = models.CharField(max_length=24, choices=InquiryType.choices, default=InquiryType.GENERAL)
    full_name = models.CharField(max_length=150)
    email = models.EmailField()
    organization = models.CharField(max_length=160, blank=True)
    role_title = models.CharField(max_length=120, blank=True)
    subject = models.CharField(max_length=200)
    message = models.TextField()
    related_product = models.ForeignKey(
        Product,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inquiries',
    )
    related_career = models.ForeignKey(
        CareerRole,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inquiries',
    )
    consent_given = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    internal_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = 'Inquiries'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['division', '-created_at'], name='website_inquiry_division_idx'),
        ]

    def __str__(self):
        return f'[{self.get_inquiry_type_display()}] {self.subject} - {self.full_name}'

    def save(self, *args, **kwargs):
        if self._state.adding and self.division_id is None and self.related_product is not None:
            self.division_id = self.related_product.division_id
        super().save(*args, **kwargs)


class SiteSettings(models.Model):
    """Singleton site-wide configuration editable in Django Admin."""

    company_name = models.CharField(max_length=150, default='Multition Health Tech')
    masthead_subtitle = models.CharField(
        max_length=200,
        default='Cardiovascular, Metabolic & Clinical AI Research',
    )
    tagline = models.CharField(
        max_length=260,
        default='Evidence-led healthcare technology, built with responsible AI, strong engineering and collaboration.',
    )
    domain = models.CharField(max_length=120, default='multition.com')
    location = models.CharField(max_length=120, default='Nairobi, Kenya')
    contact_email = models.EmailField(default='contact@multition.com')
    privacy_email = models.EmailField(default='privacy@multition.com')
    legal_status_note = models.TextField(
        default=(
            'Planning & development build. Legal entity registration details, official leadership '
            'listings and regulatory statuses are updated as formally confirmed.'
        ),
    )
    announcement_banner = models.CharField(
        max_length=300,
        blank=True,
        help_text='Optional notice displayed at the top of public pages. Leave blank to hide.',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Site Settings'
        verbose_name_plural = 'Site Settings'

    def __str__(self):
        return f'{self.company_name} Site Settings'

    @classmethod
    def load(cls):
        """Return the singleton SiteSettings row or a safe default instance."""
        defaults = getattr(settings, 'MULTITION_SITE', {})
        try:
            obj = cls.objects.first()
            if obj is not None:
                return obj
        except Exception:
            pass
        return cls(
            company_name=defaults.get('COMPANY_NAME', 'Multition Health Tech'),
            masthead_subtitle='Cardiovascular, Metabolic & Clinical AI Research',
            tagline=defaults.get('TAGLINE', ''),
            domain=defaults.get('DOMAIN', 'multition.com'),
            location=defaults.get('LOCATION', 'Nairobi, Kenya'),
            contact_email=defaults.get('CONTACT_EMAIL', 'contact@multition.com'),
            privacy_email=defaults.get('PRIVACY_EMAIL', 'privacy@multition.com'),
            legal_status_note=defaults.get('LEGAL_STATUS_NOTE', ''),
        )

    def as_site_dict(self):
        return {
            'COMPANY_NAME': self.company_name,
            'MASTHEAD_SUBTITLE': self.masthead_subtitle,
            'TAGLINE': self.tagline,
            'DOMAIN': self.domain,
            'LOCATION': self.location,
            'CONTACT_EMAIL': self.contact_email,
            'PRIVACY_EMAIL': self.privacy_email,
            'LEGAL_STATUS_NOTE': self.legal_status_note,
            'ANNOUNCEMENT_BANNER': self.announcement_banner,
        }


class SitePage(models.Model):
    """Admin-editable public website page (covers all built-in pages plus custom pages)."""

    slug = models.SlugField(max_length=80, unique=True)
    nav_label = models.CharField(max_length=100, help_text='Short label used in Django Admin and navigation.')
    route_path = models.CharField(
        max_length=120,
        blank=True,
        help_text='Built-in URL path (e.g. /about/). Leave blank for custom pages served at /p/<slug>/.',
    )
    meta_title = models.CharField(max_length=180)
    meta_description = models.CharField(max_length=320, blank=True)
    eyebrow = models.CharField(max_length=140, blank=True)
    headline = models.CharField(max_length=240)
    lead_paragraph = models.TextField(blank=True)
    notice_title = models.CharField(max_length=180, blank=True)
    notice_body = models.TextField(blank=True)
    document_version = models.CharField(max_length=40, blank=True)
    effective_date = models.CharField(max_length=80, blank=True)
    closing_heading = models.CharField(max_length=200, blank=True)
    closing_body = models.TextField(blank=True)
    is_published = models.BooleanField(default=True)
    is_custom_page = models.BooleanField(
        default=False,
        help_text='Check to publish as a standalone page at /p/<slug>/.',
    )
    display_order = models.PositiveSmallIntegerField(default=10)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_site_pages',
    )

    class Meta:
        ordering = ['display_order', 'nav_label']
        verbose_name = 'Site Page'
        verbose_name_plural = 'Site Pages'

    def __str__(self):
        return f'{self.nav_label} ({self.get_absolute_url()})'

    def get_absolute_url(self):
        if self.route_path:
            return self.route_path
        return reverse('website:custom_page', kwargs={'slug': self.slug})


class PageSection(models.Model):
    """Ordered content block editable inline inside any SitePage in Django Admin."""

    page = models.ForeignKey(SitePage, on_delete=models.CASCADE, related_name='sections')
    section_key = models.SlugField(
        max_length=64,
        blank=True,
        help_text='Optional anchor or slot key (e.g. vision, pp-scope, sec-1).',
    )
    group_name = models.CharField(
        max_length=60,
        default='extra',
        help_text='Layout group (e.g. core, principles, pathways, channels, standards, legal, extra).',
    )
    eyebrow = models.CharField(max_length=140, blank=True)
    heading = models.CharField(max_length=220)
    body = models.TextField(
        blank=True,
        help_text=(
            'Plain text separated by blank lines. Supports **bold**, `code`, bullet lines ("- "), '
            'numbered lists ("1. "), pipe tables ("| Col 1 | Col 2 |"), and tokens like '
            '{{COMPANY_NAME}}, {{LOCATION}}, {{DOMAIN}}, {{CONTACT_EMAIL}}, {{PRIVACY_EMAIL}}.'
        ),
    )
    display_order = models.PositiveSmallIntegerField(default=10)
    is_published = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['display_order', 'id']
        verbose_name = 'Page Section'
        verbose_name_plural = 'Page Sections'

    def __str__(self):
        return f'{self.page.nav_label}: {self.heading}'

    @property
    def anchor_id(self):
        return self.section_key or f'section-{self.pk}'

