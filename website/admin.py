from django.contrib import admin
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html

from website.models import CareerRole, Inquiry, NewsArticle, PageSection, Product, SitePage, SiteSettings


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    list_display = ('company_name', 'location', 'contact_email', 'privacy_email', 'updated_at')
    readonly_fields = ('updated_at',)
    fieldsets = (
        (
            'Brand Identity & Masthead',
            {
                'fields': ('company_name', 'masthead_subtitle', 'tagline', 'domain', 'location'),
            },
        ),
        (
            'Official Contact Channels',
            {
                'fields': ('contact_email', 'privacy_email'),
            },
        ),
        (
            'Site-Wide Notice & Footer Governance',
            {
                'fields': ('announcement_banner', 'legal_status_note', 'updated_at'),
            },
        ),
    )

    def has_add_permission(self, request):
        return not SiteSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        existing = SiteSettings.objects.first()
        if existing is not None:
            return redirect(reverse('admin:website_sitesettings_change', args=[existing.pk]))
        return super().changelist_view(request, extra_context=extra_context)


class PageSectionInline(admin.StackedInline):
    model = PageSection
    extra = 0
    fields = ('display_order', 'is_published', 'group_name', 'section_key', 'eyebrow', 'heading', 'body')
    ordering = ('display_order', 'id')


# /technologies/ became the products page of each division, which reads only the stage table of this Site Page.
PRODUCTS_PAGE_SLUG = 'technologies'
NOT_SHOWN = (
    'These fields are no longer shown on the website. The products page of a division is built from the products '
    'themselves. Only the sections below with the layout group "taxonomy" are still used.'
)


@admin.register(SitePage)
class SitePageAdmin(admin.ModelAdmin):
    list_display = (
        'nav_label',
        'slug',
        'route_display',
        'section_count',
        'is_published',
        'is_custom_page',
        'updated_at',
        'view_live_link',
    )
    list_filter = ('is_published', 'is_custom_page')
    search_fields = ('nav_label', 'slug', 'headline', 'lead_paragraph', 'notice_body', 'closing_body')
    prepopulated_fields = {'slug': ('nav_label',)}
    readonly_fields = ('updated_at', 'updated_by')
    ordering = ('display_order', 'nav_label')
    inlines = [PageSectionInline]
    fieldsets = (
        (
            'Page Identity & Routing',
            {
                'fields': ('nav_label', 'slug', 'route_path', 'display_order', 'is_published', 'is_custom_page'),
            },
        ),
        (
            'Header & SEO Metadata',
            {
                'fields': ('meta_title', 'meta_description', 'eyebrow', 'headline', 'lead_paragraph'),
            },
        ),
        (
            'Disclosure / Governance Callout & Document Control',
            {
                'fields': ('notice_title', 'notice_body', 'document_version', 'effective_date'),
            },
        ),
        (
            'Closing / Form Section Copy',
            {
                'fields': ('closing_heading', 'closing_body'),
            },
        ),
        (
            'Audit Metadata',
            {
                'fields': ('updated_at', 'updated_by'),
            },
        ),
    )

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if obj is None or obj.slug != PRODUCTS_PAGE_SLUG:
            return fieldsets
        used = {'nav_label', 'updated_at'}
        return [
            (name, options if used & set(options['fields']) else {**options, 'description': NOT_SHOWN})
            for name, options in fieldsets
        ]

    @admin.display(description='URL Path')
    def route_display(self, obj):
        return obj.get_absolute_url()

    @admin.display(description='Sections')
    def section_count(self, obj):
        return obj.sections.count()

    @admin.display(description='Live Page')
    def view_live_link(self, obj):
        return format_html('<a href="{}" target="_blank" rel="noopener">Open &rarr;</a>', obj.get_absolute_url())

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(PageSection)
class PageSectionAdmin(admin.ModelAdmin):
    list_display = ('page', 'display_order', 'heading', 'group_name', 'section_key', 'is_published', 'updated_at')
    list_filter = ('page', 'group_name', 'is_published')
    search_fields = ('heading', 'eyebrow', 'body', 'section_key', 'page__nav_label')
    ordering = ('page__display_order', 'display_order', 'id')


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('name', 'division', 'technology_area', 'maturity_stage', 'is_featured', 'is_published', 'display_order')
    list_filter = ('division', 'maturity_stage', 'is_featured', 'is_published')
    search_fields = ('name', 'tagline', 'technology_area', 'problem_statement')
    prepopulated_fields = {'slug': ('name',)}
    ordering = ('display_order', 'name')


@admin.register(NewsArticle)
class NewsArticleAdmin(admin.ModelAdmin):
    list_display = ('title', 'division', 'category', 'author_name', 'published_at', 'is_published')
    list_filter = ('division', 'category', 'is_published', 'published_at')
    search_fields = ('title', 'summary', 'body')
    prepopulated_fields = {'slug': ('title',)}


@admin.register(CareerRole)
class CareerRoleAdmin(admin.ModelAdmin):
    list_display = ('title', 'department', 'location', 'employment_type', 'is_open')
    list_filter = ('department', 'employment_type', 'is_open')
    search_fields = ('title', 'department', 'summary')
    prepopulated_fields = {'slug': ('title',)}


@admin.register(Inquiry)
class InquiryAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'division', 'inquiry_type', 'full_name', 'organization', 'subject', 'status')
    list_filter = ('division', 'inquiry_type', 'status', 'created_at')
    search_fields = ('full_name', 'email', 'organization', 'subject', 'message')
    readonly_fields = ('created_at', 'consent_given')
