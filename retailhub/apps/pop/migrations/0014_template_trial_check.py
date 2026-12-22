from django.conf import settings
from django.db import migrations, models
from django.db.models import F


def confirm_existing(apps, schema_editor):
    """Templates uploaded before the trial check (system design v0.37) count as confirmed."""
    PopTemplate = apps.get_model("pop", "PopTemplate")
    PopTemplate.objects.filter(confirmed_at__isnull=True).update(confirmed_at=F("uploaded_at"), confirmed_by=F("uploaded_by"))


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("pop", "0013_page_checks"),
    ]

    operations = [
        migrations.AddField(
            model_name="poptemplate",
            name="confirmed_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="确认启用时间"),
        ),
        migrations.AddField(
            model_name="poptemplate",
            name="confirmed_by",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=models.deletion.SET_NULL, related_name="+",
                to=settings.AUTH_USER_MODEL, verbose_name="确认人",
            ),
        ),
        migrations.AddField(
            model_name="poptemplate",
            name="adjust",
            field=models.JSONField(blank=True, default=dict, verbose_name="试排调整"),
        ),
        migrations.AddField(
            model_name="poptemplate",
            name="trial",
            field=models.JSONField(blank=True, default=list, verbose_name="试排结果"),
        ),
        migrations.AddField(
            model_name="poptemplate",
            name="review",
            field=models.JSONField(blank=True, default=dict, verbose_name="大模型检查"),
        ),
        migrations.RunPython(confirm_existing, migrations.RunPython.noop),
    ]
