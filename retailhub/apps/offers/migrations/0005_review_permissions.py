"""Who may review offers (system design 9): retail and admin confirm and edit, viewer only looks."""

from django.contrib.auth.management import create_permissions
from django.db import migrations

GRANTS = {
    "admin": ["view_offer", "change_offer"],
    "retail": ["view_offer", "change_offer"],
    "viewer": ["view_offer"],
}


def _permissions(apps, codenames):
    return apps.get_model("auth", "Permission").objects.filter(content_type__app_label="offers", codename__in=codenames)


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
        ("offers", "0004_offer_notes_offer_promote"),
        ("audit", "0003_create_roles"),
    ]

    operations = [
        migrations.RunPython(grant, revoke),
    ]
