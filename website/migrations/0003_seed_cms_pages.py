from django.db import migrations


def seed_initial_cms(apps, schema_editor):
    from website.cms import seed_website_cms

    seed_website_cms(apps_registry=apps)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ('website', '0002_sitesettings_sitepage_pagesection'),
    ]

    operations = [
        migrations.RunPython(seed_initial_cms, noop_reverse),
    ]
