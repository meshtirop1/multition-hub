"""CMS context loader and idempotent seeder for admin-editable public pages."""

from collections import defaultdict

from website.cms_defaults import DEFAULT_PAGES, DEFAULT_SITE_SETTINGS


def get_cms_context(slug: str) -> dict:
    """Load an admin-editable SitePage and its published PageSections for a public view."""
    from website.models import SitePage

    try:
        page = (
            SitePage.objects.prefetch_related('sections')
            .filter(slug=slug, is_published=True)
            .first()
        )
    except Exception:
        page = None

    sections_by_key = {}
    sections_by_group = defaultdict(list)
    ordered_sections = []

    if page is not None:
        for sec in page.sections.all():
            if not sec.is_published:
                continue
            ordered_sections.append(sec)
            if sec.section_key:
                sections_by_key[sec.section_key] = sec
            group = sec.group_name or 'extra'
            sections_by_group[group].append(sec)

    return {
        'cms_page': page,
        'cms_sections': sections_by_key,
        'cms_groups': dict(sections_by_group),
        'cms_ordered_sections': ordered_sections,
        'cms_extra_sections': sections_by_group.get('extra', []),
    }


def seed_website_cms(apps_registry=None) -> tuple[int, int]:
    """Idempotently create default SiteSettings, SitePages, and PageSections.

    Never overwrites existing admin-edited records.
    """
    if apps_registry is not None:
        SiteSettings = apps_registry.get_model('website', 'SiteSettings')
        SitePage = apps_registry.get_model('website', 'SitePage')
        PageSection = apps_registry.get_model('website', 'PageSection')
    else:
        from website.models import PageSection, SitePage, SiteSettings

    if not SiteSettings.objects.exists():
        SiteSettings.objects.create(**DEFAULT_SITE_SETTINGS)

    created_pages = 0
    created_sections = 0

    for spec in DEFAULT_PAGES:
        sections_spec = spec.get('sections', [])
        page_fields = {k: v for k, v in spec.items() if k != 'sections'}
        slug = page_fields.pop('slug')
        page, was_created = SitePage.objects.get_or_create(slug=slug, defaults=page_fields)
        if was_created:
            created_pages += 1

        # Seed missing sections only when page was newly created or has zero sections
        if was_created or not page.sections.exists():
            for sec_spec in sections_spec:
                PageSection.objects.create(page=page, **sec_spec)
                created_sections += 1

    return created_pages, created_sections
