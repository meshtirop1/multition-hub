from django.db import migrations, models


def give_to_super_administrators(apps, schema_editor):
    apps.get_model('accounts', 'Role').objects.filter(slug='super-administrator').update(can_restore_backups=True)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0008_refuse_control_characters'),
    ]

    operations = [
        migrations.AddField(
            model_name='role',
            name='can_restore_backups',
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(give_to_super_administrators, migrations.RunPython.noop),
    ]
