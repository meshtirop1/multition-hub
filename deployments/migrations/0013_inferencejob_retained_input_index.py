"""Add a partial index for kept model inputs so the nightly purge skips rows with no kept input."""

from django.db import migrations, models


class AddIndexConcurrentlyIfPostgres(migrations.AddIndex):
    """Build the index concurrently on PostgreSQL so inference writes are not blocked."""

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        model = to_state.apps.get_model(app_label, self.model_name)
        if not self.allow_migrate_model(schema_editor.connection.alias, model):
            return
        if schema_editor.connection.vendor == 'postgresql' and not schema_editor.connection.in_atomic_block:
            schema_editor.add_index(model, self.index, concurrently=True)
        else:
            schema_editor.add_index(model, self.index)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        model = from_state.apps.get_model(app_label, self.model_name)
        if not self.allow_migrate_model(schema_editor.connection.alias, model):
            return
        if schema_editor.connection.vendor == 'postgresql' and not schema_editor.connection.in_atomic_block:
            schema_editor.remove_index(model, self.index, concurrently=True)
        else:
            schema_editor.remove_index(model, self.index)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('deployments', '0012_modelpackage_artifact_format'),
    ]

    operations = [
        AddIndexConcurrentlyIfPostgres(
            model_name='inferencejob',
            index=models.Index(
                condition=models.Q(('retained_input__isnull', False)),
                fields=['deployment'],
                name='deployments_job_retained_idx',
            ),
        ),
    ]
