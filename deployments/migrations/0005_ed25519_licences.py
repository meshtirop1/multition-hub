from django.db import migrations, models


class Migration(migrations.Migration):
    """Ed25519 signatures are 128 hex characters. Existing licenses are re-signed by manage.py reissue_licenses."""

    dependencies = [
        ('deployments', '0004_modelpackage_is_for_sale'),
    ]

    operations = [
        migrations.AlterField(
            model_name='modellicensecertificate',
            name='signature_hex',
            field=models.CharField(blank=True, max_length=128),
        ),
    ]
