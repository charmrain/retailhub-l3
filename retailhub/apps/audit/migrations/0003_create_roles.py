"""The four Retail Hub roles (system design 9 and 13.1).

Only `auditor` gets a permission now (viewing the audit log). The others get
theirs as the Offer, Overview and POP pages are built.
"""

from django.contrib.auth.management import create_permissions
from django.db import migrations

ROLES = ("admin", "retail", "viewer", "auditor")


def create_roles(apps, schema_editor):
    # Permissions are normally created after all migrations run; create them now so they can be assigned.
    for app_config in apps.get_app_configs():
        app_config.models_module = True
        create_permissions(app_config, apps=apps, verbosity=0)
        app_config.models_module = None

    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    for name in ROLES:
        Group.objects.get_or_create(name=name)

    view_audit_log = Permission.objects.get(content_type__app_label="audit", codename="view_auditlog")
    Group.objects.get(name="auditor").permissions.add(view_audit_log)


def remove_roles(apps, schema_editor):
    apps.get_model("auth", "Group").objects.filter(name__in=ROLES).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("audit", "0002_append_only_trigger"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(create_roles, remove_roles),
    ]
