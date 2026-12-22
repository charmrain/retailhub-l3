"""Retail users look after brand logos by brand name (system design 5.12, 9): each logo's digest and
visible size, filled in for the logos already saved, and the permissions for Retail."""

import hashlib
import io

from django.contrib.auth.management import create_permissions
from django.db import migrations, models

GRANTS = {"retail": ["view_brandlogo", "change_brandlogo"]}


def _permissions(apps, codenames):
    return apps.get_model("auth", "Permission").objects.filter(content_type__app_label="pop", codename__in=codenames)


def measure(apps, schema_editor):
    from apps.pop.logos import LogoError, logo_size

    BrandLogo = apps.get_model("pop", "BrandLogo")
    for logo in BrandLogo.objects.exclude(image=""):
        try:
            with logo.image.open("rb") as source:
                data = source.read()
        except OSError:
            continue  # a lost file counts as no logo
        logo.digest = hashlib.sha256(data).hexdigest()
        try:
            logo.width_px, logo.height_px = logo_size(io.BytesIO(data))
        except (OSError, LogoError):
            pass
        logo.save(update_fields=["digest", "width_px", "height_px"])


def grant(apps, schema_editor):
    # Permissions are normally created after all migrations run; create them now so they can be assigned.
    for app_config in apps.get_app_configs():
        app_config.models_module = True
        create_permissions(app_config, apps=apps, verbosity=0)
        app_config.models_module = None
    Group = apps.get_model("auth", "Group")
    for name, codenames in GRANTS.items():
        group, _ = Group.objects.get_or_create(name=name)
        group.permissions.add(*_permissions(apps, codenames))


def revoke(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    for name, codenames in GRANTS.items():
        for group in Group.objects.filter(name=name):
            group.permissions.remove(*_permissions(apps, codenames))


class Migration(migrations.Migration):

    dependencies = [
        ("pop", "0010_decks_of_several_villages"),
    ]

    operations = [
        migrations.AddField(
            model_name="brandlogo",
            name="digest",
            field=models.CharField(blank=True, max_length=64, verbose_name="图片指纹"),
        ),
        migrations.AddField(
            model_name="brandlogo",
            name="width_px",
            field=models.PositiveIntegerField(blank=True, null=True, verbose_name="Logo 宽（像素）"),
        ),
        migrations.AddField(
            model_name="brandlogo",
            name="height_px",
            field=models.PositiveIntegerField(blank=True, null=True, verbose_name="Logo 高（像素）"),
        ),
        migrations.RunPython(measure, migrations.RunPython.noop),
        migrations.RunPython(grant, revoke),
    ]
