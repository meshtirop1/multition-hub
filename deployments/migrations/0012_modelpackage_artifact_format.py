from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('deployments', '0011_zero_test_key_billable_units'),
    ]

    operations = [
        migrations.AlterField(
            model_name='modelpackage',
            name='artifact_format',
            field=models.CharField(
                choices=[
                    ('onnx', 'ONNX Runtime (Cross-Platform CPU/NPU)'),
                    ('tensorrt', 'NVIDIA TensorRT Engine (Hospital GPU / Jetson)'),
                    ('tflite', 'TensorFlow Lite / Edge MCU (Portable Hardware)'),
                    ('docker_oci', 'Signed Docker OCI Appliance (Hospital On-Prem)'),
                    ('coreml', 'CoreML / Mobile SDK Bundle (iOS / Android)'),
                    ('json_bundle', 'JSON Model Bundle (model_bundle.json)'),
                ],
                default='onnx',
                max_length=24,
            ),
        ),
    ]
