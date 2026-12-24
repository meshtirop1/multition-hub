"""The home page now speaks for the whole group. Text an administrator has edited is never replaced."""

from django.db import migrations

# The text the site was first seeded with. Only a field that still holds it is changed.
OLD_HOME = {
    'meta_title': 'Multition Health Tech | Cardiovascular Research, Diabetes Care & Clinical Software',
    'meta_description': (
        'Multition Health Tech (Nairobi, Kenya) develops proprietary software and research tools for ECG signal '
        'analysis, longitudinal diabetes and metabolic studies, medical imaging, and computational biology.'
    ),
    'headline': 'Cardiovascular and metabolic research, built by engineers and clinicians.',
    'lead_paragraph': (
        '**{{COMPANY_NAME}}** ({{LOCATION}}) develops proprietary software and research tools for '
        '**ECG signal analysis**, **longitudinal diabetes and metabolic studies**, medical imaging, '
        'and computational biology, guided by formal validation, data privacy, and physician oversight.'
    ),
    'closing_heading': 'Collaborate With Multition Health Tech',
    'closing_body': (
        'Select an inquiry track to connect directly with our clinical, research, or partnerships team in Nairobi.'
    ),
}
OLD_SUBTITLE = 'Cardiovascular, Metabolic & Clinical AI Research'
# The heart, glucose and eight-gate sections move to the Research page with their text.
MOVED_TO_RESEARCH = {'cardio': 40, 'diabetes': 50, 'research_pathway': 60, 'eight_gates': 65}


def update_home(apps, schema_editor):
    from website.cms_defaults import DEFAULT_PAGES, DEFAULT_SITE_SETTINGS

    SitePage = apps.get_model('website', 'SitePage')
    PageSection = apps.get_model('website', 'PageSection')
    apps.get_model('website', 'SiteSettings').objects.filter(masthead_subtitle=OLD_SUBTITLE).update(
        masthead_subtitle=DEFAULT_SITE_SETTINGS['masthead_subtitle']
    )

    home = SitePage.objects.filter(slug='home').first()
    if home is None:
        return
    new_home = next(page for page in DEFAULT_PAGES if page['slug'] == 'home')
    for field, old in OLD_HOME.items():
        if getattr(home, field) == old:
            setattr(home, field, new_home[field])
    home.save()

    research = SitePage.objects.filter(slug='research').first()
    if research is not None:
        for key, order in MOVED_TO_RESEARCH.items():
            if not research.sections.filter(section_key=key).exists():
                home.sections.filter(section_key=key).update(page=research, group_name='clinical', display_order=order)
    # The product list has its own page, which the new home links to. The text is kept, not shown.
    home.sections.filter(section_key='solutions').update(is_published=False)

    present = set(home.sections.values_list('section_key', flat=True))
    PageSection.objects.bulk_create(
        PageSection(page=home, **section) for section in new_home['sections'] if section['section_key'] not in present
    )


class Migration(migrations.Migration):

    dependencies = [
        ('website', '0007_division_required'),
    ]

    operations = [
        migrations.RunPython(update_home, migrations.RunPython.noop),
    ]
