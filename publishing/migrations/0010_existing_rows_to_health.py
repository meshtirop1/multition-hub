"""Everything that existed before divisions belongs to Health.

Kept apart from the schema changes because PostgreSQL cannot alter a table with pending row changes.
"""

from django.db import migrations

from divisions.migrations._seed import existing_rows_to_health


class Migration(migrations.Migration):

    dependencies = [
        ('publishing', '0009_division'),
    ]

    operations = [
        migrations.RunPython(existing_rows_to_health('publishing', 'Journal'), migrations.RunPython.noop),
    ]
