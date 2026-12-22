"""The admin role's part of the admin site (system design 9): sync records, AI call logs and the
synced data, read-only, plus running sync and AI processing by hand. Users and roles stay with
superusers, so an admin can't give themselves the auditor role."""

from django.contrib.auth.management import create_permissions
from django.db import migrations
from django.db.models import Q

ADMIN_GRANTS = [
    ("offers", "run_jobs"),
    ("offers", "view_syncrun"),
    ("offers", "view_offersubmission"),
    ("offers", "view_offersubmissionversion"),
    ("offers", "view_offercomparison"),
    ("offers", "view_lyoffer"),
    ("stores", "view_store"),
    ("ai", "view_aicalllog"),
]


def _permissions(apps):
    match = Q(pk__in=[])
    for app_label, codename in ADMIN_GRANTS:
        match |= Q(content_type__app_label=app_label, codename=codename)
    return apps.get_model("auth", "Permission").objects.filter(match)


def grant(apps, schema_editor):
    # Permissions are normally created after all migrations run; create them now so they can be assigned.
    for app_config in apps.get_app_configs():
        app_config.models_module = True
        create_permissions(app_config, apps=apps, verbosity=0)
        app_config.models_module = None
    group, _ = apps.get_model("auth", "Group").objects.get_or_create(name="admin")
    group.permissions.add(*_permissions(apps))


def revoke(apps, schema_editor):
    for group in apps.get_model("auth", "Group").objects.filter(name="admin"):
        group.permissions.remove(*_permissions(apps))


class Migration(migrations.Migration):

    dependencies = [
        ("offers", "0005_review_permissions"),
        ("stores", "0001_initial"),
        ("ai", "0001_initial"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="syncrun",
            options={
                "ordering": ["-started_at"],
                "permissions": [("run_jobs", "可以在后台手动运行同步和 AI 处理")],
                "verbose_name": "同步记录",
                "verbose_name_plural": "同步记录",
            },
        ),
        migrations.RunPython(grant, revoke),
    ]
