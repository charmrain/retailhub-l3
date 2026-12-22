from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("offers", "0017_manual_pipeline_steps")]

    operations = [
        migrations.AddField(
            model_name="lyoffer",
            name="standardized_copy",
            field=models.JSONField(blank=True, default=dict, verbose_name="标准化文案"),
        ),
    ]
