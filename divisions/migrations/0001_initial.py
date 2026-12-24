import divisions.addresses
import divisions.theme
import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='Division',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(help_text='Without the word Multition, for example "Health Tech". Pages add the group name where needed.', max_length=80, unique=True)),
                ('nav_label', models.CharField(help_text='Short name for the top menu, for example "Health".', max_length=24, verbose_name='menu label')),
                ('slug', models.SlugField(help_text='The division lives at /address/. It cannot change while the division is live.', max_length=40, unique=True, validators=[django.core.validators.RegexValidator('^[a-z][a-z0-9]*(-[a-z0-9]+)*\\Z', 'Use lowercase letters, numbers and single hyphens, starting with a letter. For example: health.'), divisions.addresses.validate_slug_not_reserved], verbose_name='address')),
                ('status', models.CharField(choices=[('draft', 'Draft (not public)'), ('live', 'Live')], default='draft', help_text='Visitors see only live divisions. The address of a draft shows "page not found".', max_length=12)),
                ('order', models.PositiveSmallIntegerField(default=10, help_text='Lower numbers come first in menus.')),
                ('is_regulated', models.BooleanField(default=False, help_text='Tick when the work needs extra legal or safety controls, such as patient data.', verbose_name='regulated')),
                ('color_main', models.CharField(help_text='For example #0B6668. White text on it must be easy to read.', max_length=7, validators=[divisions.theme.validate_hex_color, divisions.theme.validate_white_text_contrast], verbose_name='main colour')),
                ('color_tint', models.CharField(help_text='A very light version of the main colour, for backgrounds. For example #EAF7F7.', max_length=7, validators=[divisions.theme.validate_hex_color], verbose_name='tint')),
                ('motif', models.CharField(choices=[('plain', 'Plain, no drawing'), ('signal', 'Signal traces'), ('field', 'Field rows and contours'), ('route', 'Routes and stops')], default='plain', help_text='The kind of line drawing the division pages use.', max_length=12, verbose_name='picture language')),
                ('manager', models.ForeignKey(blank=True, help_text='The person who runs this division. This does not give them any permission.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='managed_divisions', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ['order', 'name'],
            },
        ),
        migrations.CreateModel(
            name='DivisionModule',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('module', models.CharField(choices=[('services', 'Services'), ('products', 'Products'), ('research', 'Research'), ('journals', 'Journals'), ('internships', 'Internships'), ('ai_models', 'AI models'), ('news', 'News')], max_length=16)),
                ('division', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='modules', to='divisions.division')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('division', 'module'), name='divisions_module_once_per_division')],
            },
        ),
    ]
