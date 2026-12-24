"""
Helpers for data migrations. Django skips this file as a migration because of the leading underscore.

Treat it like a migration: it describes the rows as they were first created, so do not edit the values.
"""

SEEDED = [
    {
        'slug': 'health', 'name': 'Health Tech', 'nav_label': 'Health', 'status': 'live', 'order': 10,
        'is_regulated': True, 'color_main': '#0B6668', 'color_tint': '#EAF7F7', 'motif': 'signal',
    },
    {
        'slug': 'agriculture', 'name': 'Agriculture', 'nav_label': 'Agriculture', 'status': 'draft', 'order': 20,
        'is_regulated': False, 'color_main': '#3D6B1F', 'color_tint': '#F0F5E8', 'motif': 'field',
    },
    {
        'slug': 'transport', 'name': 'Transport', 'nav_label': 'Transport', 'status': 'draft', 'order': 30,
        'is_regulated': False, 'color_main': '#A8430A', 'color_tint': '#FCF0E8', 'motif': 'route',
    },
]
MODULES = ['services', 'products', 'research', 'journals', 'internships', 'ai_models', 'news']


def ensure_division(apps, spec):
    """Create the division with every module on, or return the existing one unchanged."""
    division, created = apps.get_model('divisions', 'Division').objects.get_or_create(
        slug=spec['slug'], defaults=spec
    )
    if created:
        DivisionModule = apps.get_model('divisions', 'DivisionModule')
        DivisionModule.objects.bulk_create([DivisionModule(division=division, module=key) for key in MODULES])
    return division


def existing_rows_to_health(app_label, *model_names):
    """A RunPython step that files every row without a division under Health."""

    def forwards(apps, schema_editor):
        health = ensure_division(apps, SEEDED[0])
        for name in model_names:
            apps.get_model(app_label, name).objects.filter(division__isnull=True).update(division=health)

    return forwards
