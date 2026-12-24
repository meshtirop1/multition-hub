from importlib import import_module

from django.db import migrations

from divisions.migrations._home_words import HOME_WORDS
from divisions.migrations._seed import MODULES, SEEDED

PANEL_TEXT = import_module('divisions.migrations.0003_division_panel_text').PANEL_TEXT


def write_home_pages(apps, schema_editor):
    """Give the three first divisions their words, unless somebody already wrote some."""
    Division = apps.get_model('divisions', 'Division')
    HomeBlock = apps.get_model('divisions', 'HomeBlock')
    for slug, words in HOME_WORDS.items():
        division = Division.objects.filter(slug=slug).first()
        if division is None or HomeBlock.objects.filter(division=division).exists():
            continue
        HomeBlock.objects.bulk_create([
            HomeBlock(division=division, section=section, order=number * 10, title=title, text=text, note=note)
            for number, (section, title, text, note) in enumerate(words, start=1)
        ])


def publish_untouched_drafts(apps, schema_editor):
    """Agriculture and Transport were drafts only because their pages were missing. Leave edited ones alone."""
    Division = apps.get_model('divisions', 'Division')
    for spec in SEEDED:
        if spec['status'] != 'draft':
            continue
        intro, highlights = PANEL_TEXT[spec['slug']]
        division = Division.objects.filter(
            **spec, intro=intro, highlights=highlights, manager__isnull=True
        ).first()
        if division and set(division.modules.values_list('module', flat=True)) == set(MODULES):
            division.status = 'live'
            division.save(update_fields=['status'])


class Migration(migrations.Migration):

    dependencies = [
        ('divisions', '0004_home_blocks'),
    ]

    operations = [
        # Going back keeps the status. The words go with their table when 0004 is reversed.
        migrations.RunPython(write_home_pages, migrations.RunPython.noop),
        migrations.RunPython(publish_untouched_drafts, migrations.RunPython.noop),
    ]
