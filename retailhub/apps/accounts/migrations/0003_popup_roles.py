from django.contrib.auth.management import create_permissions
from django.db import migrations, models


ROLE_PERMISSIONS = {
    "popup_viewer": ("view_booking",),
    "popup_booker": ("view_booking", "add_booking"),
    "popup_approver": ("view_booking", "add_booking", "approve_booking"),
}


def grant_popup_permissions(apps, schema_editor):
    alias = schema_editor.connection.alias
    event_config = apps.get_app_config("events")
    old_module = getattr(event_config, "models_module", None)
    try:
        event_config.models_module = True
        create_permissions(event_config, apps=apps, using=alias, verbosity=0)
    finally:
        event_config.models_module = old_module
    permission = apps.get_model("auth", "Permission").objects.using(alias)
    groups = apps.get_model("auth", "Group").objects.using(alias)
    for name, codenames in ROLE_PERMISSIONS.items():
        group, _ = groups.get_or_create(name=name)
        group.permissions.add(*permission.filter(
            content_type__app_label="events", content_type__model="booking", codename__in=codenames,
        ))


def revoke_popup_permissions(apps, schema_editor):
    alias = schema_editor.connection.alias
    permission = apps.get_model("auth", "Permission").objects.using(alias)
    groups = apps.get_model("auth", "Group").objects.using(alias)
    for group in groups.filter(name__in=ROLE_PERMISSIONS):
        group.permissions.remove(*permission.filter(
            content_type__app_label="events", content_type__model="booking", codename__in=ROLE_PERMISSIONS[group.name],
        ))


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0002_ldap_access"),
        ("events", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="accessrequest",
            name="requested_popup_role",
            field=models.CharField(
                "申请 Pop-up 角色", max_length=16, blank=True,
                choices=[("popup_viewer", "Pop-up Viewer"), ("popup_booker", "Pop-up Booker"),
                         ("popup_approver", "Pop-up Approver")],
            ),
        ),
        migrations.RunPython(grant_popup_permissions, revoke_popup_permissions),
    ]
