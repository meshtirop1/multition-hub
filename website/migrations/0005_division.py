import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('divisions', '0002_seed_divisions'),
        ('website', '0004_site_defaults_multition_com'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='division',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='products', to='divisions.division'),
        ),
        migrations.AddField(
            model_name='newsarticle',
            name='division',
            field=models.ForeignKey(blank=True, db_index=False, help_text='Leave empty for news about the whole Multition group.', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='news_articles', to='divisions.division'),
        ),
        migrations.AddField(
            model_name='inquiry',
            name='division',
            field=models.ForeignKey(blank=True, db_index=False, help_text='Empty when the message is for the whole group. Filled in from the product when one is chosen.', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='inquiries', to='divisions.division'),
        ),
        migrations.AddIndex(
            model_name='newsarticle',
            index=models.Index(fields=['division', 'is_published', '-published_at'], name='website_news_division_idx'),
        ),
        migrations.AddIndex(
            model_name='inquiry',
            index=models.Index(fields=['division', '-created_at'], name='website_inquiry_division_idx'),
        ),
    ]
