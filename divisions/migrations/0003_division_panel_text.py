from django.db import migrations, models

# From the approved design, without the number of journals, which the database knows better.
PANEL_TEXT = {
    'health': (
        'Heart signals, medical images and diabetes care, with a clinician in every loop.',
        'Medical data annotation\nClinical AI validation\nOpen-access journals',
    ),
    'agriculture': (
        'Crops, soil and weather read from the air and the ground, in time to act.',
        'Drone and satellite image labelling\nCrop disease and yield models\nFirst journal in preparation',
    ),
    'transport': (
        'Safer roads and fuller vehicles, planned from how people really move.',
        'Traffic video labelling\nFleet and demand analytics\nFirst journal in preparation',
    ),
}


def seed_panel_text(apps, schema_editor):
    Division = apps.get_model('divisions', 'Division')
    for slug, (intro, highlights) in PANEL_TEXT.items():
        Division.objects.filter(slug=slug, intro='', highlights='').update(intro=intro, highlights=highlights)


class Migration(migrations.Migration):

    dependencies = [
        ('divisions', '0002_seed_divisions'),
    ]

    operations = [
        migrations.AddField(
            model_name='division',
            name='intro',
            field=models.CharField(blank=True, default='', help_text="One sentence for the division's panel on the group home page.", max_length=200, verbose_name='introduction'),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='division',
            name='highlights',
            field=models.TextField(blank=True, default='', help_text='Short points under the introduction, one on each line. List only what the division really offers.'),
            preserve_default=False,
        ),
        migrations.RunPython(seed_panel_text, migrations.RunPython.noop),
    ]
