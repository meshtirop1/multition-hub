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
# The text that takes its place. A copy, so that later changes to the defaults do not change this migration.
NEW_HOME = {
    'meta_title': 'Multition | Research, software and AI for health, farming and transport',
    'meta_description': (
        'Multition in Nairobi, Kenya publishes journals, trains interns, and researches and builds software '
        'and AI for health, farming and transport.'
    ),
    'headline': 'Research, software and AI for health, farming and transport',
    'lead_paragraph': (
        'Multition publishes journals, trains interns, and researches and builds software and AI models.'
    ),
    'closing_heading': '',
    'closing_body': '',
}
NEW_SECTIONS = [
    {
        'section_key': 'paths',
        'group_name': 'home',
        'display_order': 10,
        'heading': 'What brings you here?',
        'body': '',
    },
    {
        'section_key': 'path-paper',
        'group_name': 'paths',
        'display_order': 20,
        'heading': 'I have a paper to publish',
        'body': 'Choose a journal, upload once, and follow every step to the decision.',
    },
    {
        'section_key': 'path-internship',
        'group_name': 'paths',
        'display_order': 30,
        'heading': 'I want an internship',
        'body': 'Real tasks, a named supervisor and a certificate anyone can verify.',
    },
    {
        'section_key': 'path-data',
        'group_name': 'paths',
        'display_order': 40,
        'heading': 'I need data labelled',
        'body': 'Tell us what you have and what you need marked, and we will talk it through.',
    },
    {
        'section_key': 'path-model',
        'group_name': 'paths',
        'display_order': 50,
        'heading': 'I want to rent a model',
        'body': 'See what each model studies and how far it has come.',
    },
    {
        'section_key': 'models',
        'group_name': 'home',
        'display_order': 60,
        'heading': 'Our models, where you need them',
        'body': 'We are preparing three ways to use our models. Models still in research are shown but not for sale.',
    },
    {
        'section_key': 'models-shared',
        'group_name': 'model_options',
        'display_order': 61,
        'heading': 'Shared',
        'body': 'Call it through our API. Many clients share the servers, which keeps the cost down.',
    },
    {
        'section_key': 'models-dedicated',
        'group_name': 'model_options',
        'display_order': 62,
        'heading': 'Dedicated',
        'body': 'Your own running copy, with reserved capacity.',
    },
    {
        'section_key': 'models-on-site',
        'group_name': 'model_options',
        'display_order': 63,
        'heading': 'On your server',
        'body': 'Runs inside your building, even offline, so your data stays with you.',
    },
    {
        'section_key': 'news',
        'group_name': 'home',
        'display_order': 90,
        'heading': 'News & Briefings',
        'body': 'Governance notes, methodology briefings, and institutional announcements from our research teams.',
    },
]
OLD_SUBTITLE = 'Cardiovascular, Metabolic & Clinical AI Research'
NEW_SUBTITLE = 'Research, software and AI for health, farming and transport'
# The heart, glucose and eight-gate sections move to the Research page with their text.
MOVED_TO_RESEARCH = {'cardio': 40, 'diabetes': 50, 'research_pathway': 60, 'eight_gates': 65}


def update_home(apps, schema_editor):
    SitePage = apps.get_model('website', 'SitePage')
    PageSection = apps.get_model('website', 'PageSection')
    apps.get_model('website', 'SiteSettings').objects.filter(masthead_subtitle=OLD_SUBTITLE).update(
        masthead_subtitle=NEW_SUBTITLE
    )
    # Its address moved, and the admin links to it.
    SitePage.objects.filter(slug='technologies', route_path='/technologies/').update(route_path='/health/products/')

    home = SitePage.objects.filter(slug='home').first()
    if home is None:
        return
    for field, old in OLD_HOME.items():
        if getattr(home, field) == old:
            setattr(home, field, NEW_HOME[field])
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
        PageSection(page=home, **section) for section in NEW_SECTIONS if section['section_key'] not in present
    )


class Migration(migrations.Migration):

    dependencies = [
        ('website', '0007_division_required'),
    ]

    operations = [
        migrations.RunPython(update_home, migrations.RunPython.noop),
    ]
