from django.db import migrations, models

from divisions.migrations._seed import ensure_division

TOURISM = {
    'slug': 'tourism', 'name': 'Tourism', 'nav_label': 'Tourism', 'status': 'live', 'order': 40,
    'is_regulated': False, 'color_main': '#8A2F5B', 'color_tint': '#FBEFF5', 'motif': 'trail',
    'intro': 'Fuller seasons and better visits, planned from what guests really do and say.',
    'highlights': 'Visitor forecasts\nGuest feedback analysis\nFirst journal in preparation',
}
# Section, title, text.
TOURISM_WORDS = [
    ('hero', 'Know the season before the guests arrive',
     'Bookings, visitor numbers, weather and what guests write, turned into a clear plan for hotels, parks and '
     'tour operators.'),
    ('services', 'What we do for hotels, parks and tour operators', ''),
    ('service', 'Visitor forecasts', 'How many guests to expect, by week and by place.'),
    ('service', 'Guest feedback analysis', 'Reviews and comments, sorted by what guests liked and what went wrong.'),
    ('service', 'Picture and video labelling',
     'Landscapes, wildlife, buildings and signs, marked to your guide and checked before you get them.'),
    ('service', 'Booking and tour software', 'Rooms, trips, guides and payments in one place.'),
    ('service', 'Studies for parks and heritage sites',
     'How many visitors a place can take, and what a visit brings to the people who live there.'),
    ('promise', 'A holiday stays private',
     'Labelling starts only after a named person confirms that nobody can be recognised in the data.'),
    ('internships', 'Spend a season with the tourism team',
     'Real tasks, a named supervisor and a certificate that anyone can check.'),
]
JOURNAL_WORDS = ('Open-access journals', 'Independent peer review, and a named editor behind every decision.')


def add_tourism(apps, schema_editor):
    """Create the division with its words, unless somebody already made one in the admin."""
    Division = apps.get_model('divisions', 'Division')
    if not Division.objects.filter(models.Q(slug=TOURISM['slug']) | models.Q(name=TOURISM['name'])).exists():
        tourism = ensure_division(apps, TOURISM)
        HomeBlock = apps.get_model('divisions', 'HomeBlock')
        HomeBlock.objects.bulk_create([
            HomeBlock(division=tourism, section=section, order=number * 10, title=title, text=text)
            for number, (section, title, text) in enumerate(TOURISM_WORDS, start=1)
        ])


def refresh_pages(apps, schema_editor):
    """A site that is running keeps the list of divisions for some minutes. Signals do not see what a migration does."""
    from divisions.services import invalidate_divisions

    invalidate_divisions()


def add_journal_words(apps, schema_editor):
    """The words beside the journals of a division. The page shows them once a journal is open."""
    HomeBlock = apps.get_model('divisions', 'HomeBlock')
    title, text = JOURNAL_WORDS
    for division in apps.get_model('divisions', 'Division').objects.filter(slug__in=['agriculture', 'transport', 'tourism']):
        HomeBlock.objects.get_or_create(
            division=division, section='journals', defaults={'order': 85, 'title': title, 'text': text}
        )


class Migration(migrations.Migration):

    dependencies = [
        ('divisions', '0005_home_words'),
    ]

    operations = [
        migrations.AlterField(
            model_name='division',
            name='motif',
            field=models.CharField(choices=[('plain', 'Plain, no drawing'), ('signal', 'Signal traces'), ('field', 'Field rows and contours'), ('route', 'Routes and stops'), ('trail', 'Hills and a trail')], default='plain', help_text='The kind of line drawing the division pages use.', max_length=12, verbose_name='picture language'),
        ),
        # Going back keeps the division, because records may already belong to it.
        migrations.RunPython(add_tourism, migrations.RunPython.noop),
        migrations.RunPython(add_journal_words, migrations.RunPython.noop),
        migrations.RunPython(refresh_pages, migrations.RunPython.noop),
    ]
