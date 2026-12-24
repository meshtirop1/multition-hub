from django.db import migrations

from divisions.migrations._seed import SEEDED, ensure_division


def seed(apps, schema_editor):
    for spec in SEEDED:
        ensure_division(apps, spec)


class Migration(migrations.Migration):

    dependencies = [
        ('divisions', '0001_initial'),
    ]

    operations = [
        # Going back keeps the rows. They go with the tables if 0001 is reversed too.
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
