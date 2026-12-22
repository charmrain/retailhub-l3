"""Login events and user / role changes, recorded wherever they happen
(login page, Django admin, manage.py commands)."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save
from django.dispatch import receiver

from apps.accounts.models import VillageAccess
from apps.audit.events import record_event
from apps.audit.models import AuditLog

User = get_user_model()

# User fields whose changes are recorded. Password changes are recorded as "changed", never the hash.
TRACKED_USER_FIELDS = ("username", "email", "is_active", "is_staff", "is_superuser")


@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    timings = getattr(request, "ldap_timings", None)
    detail = {"ldap_timings": timings} if timings else {}
    grant = getattr(request, "retail_auto_grant", None)
    if grant:
        detail["retail_auto_grant"] = grant
    record_event(AuditLog.Category.AUTH, "login_success", request=request, user=user,
                 detail=detail or None,
                 duration_ms=round(timings["backend_ms"]) if timings else None)


@receiver(user_login_failed)
def on_login_failed(sender, credentials, request=None, **kwargs):
    record_event(
        AuditLog.Category.AUTH,
        "login_failed",
        request=request,
        username=str(credentials.get("username", "")),
        result=AuditLog.Result.DENIED,
    )


@receiver(user_logged_out)
def on_logout(sender, request, user, **kwargs):
    record_event(AuditLog.Category.AUTH, "logout", request=request, user=user)


@receiver(pre_save, sender=User)
def remember_user_before_save(sender, instance, **kwargs):
    instance._audit_before = User.objects.filter(pk=instance.pk).values(*TRACKED_USER_FIELDS, "password").first()


@receiver(post_save, sender=User)
def on_user_saved(sender, instance, created, update_fields=None, **kwargs):
    if update_fields is not None and set(update_fields) == {"last_login"}:
        return  # every login updates last_login; the login itself is already recorded
    before = getattr(instance, "_audit_before", None)
    if created or before is None:
        detail = {"username": instance.get_username(), **{f: getattr(instance, f) for f in TRACKED_USER_FIELDS[2:]}}
        record_event(AuditLog.Category.ADMIN, "user_create", object_type="user", object_id=instance.pk, detail=detail)
        return
    changes = {
        field: [before[field], getattr(instance, field)]
        for field in TRACKED_USER_FIELDS
        if before[field] != getattr(instance, field)
    }
    if before["password"] != instance.password:
        changes["password"] = "changed"
    if changes:
        record_event(
            AuditLog.Category.ADMIN,
            "user_update",
            object_type="user",
            object_id=instance.pk,
            detail={"username": instance.get_username(), "changes": changes},
        )


@receiver(post_delete, sender=User)
def on_user_deleted(sender, instance, **kwargs):
    record_event(
        AuditLog.Category.ADMIN,
        "user_delete",
        object_type="user",
        object_id=instance.pk,
        detail={"username": instance.get_username()},
    )


@receiver(m2m_changed, sender=User.groups.through)
def on_user_groups_changed(sender, instance, action, reverse, pk_set, **kwargs):
    if action not in ("post_add", "post_remove", "pre_clear"):
        return
    change = "added" if action == "post_add" else "removed"
    if reverse:  # group.user_set.add(...): instance is the group, pk_set the users
        users = instance.user_set.all() if action == "pre_clear" else User.objects.filter(pk__in=pk_set or [])
        pairs = [(user, instance.name) for user in users]
    elif action == "pre_clear":  # user.groups.clear(): pk_set is empty, so read the groups before they go
        pairs = [(instance, name) for name in instance.groups.values_list("name", flat=True)]
    else:
        pairs = [(instance, name) for name in Group.objects.filter(pk__in=pk_set or []).values_list("name", flat=True)]
    for user, group_name in pairs:
        record_event(
            AuditLog.Category.ADMIN,
            "user_role_change",
            object_type="user",
            object_id=user.pk,
            detail={"username": user.get_username(), change: [group_name]},
        )


@receiver(m2m_changed, sender=Group.permissions.through)
def on_group_permissions_changed(sender, instance, action, reverse, pk_set, **kwargs):
    if action not in ("post_add", "post_remove", "post_clear") or reverse:
        return
    record_event(
        AuditLog.Category.ADMIN,
        "role_permission_change",
        object_type="group",
        object_id=instance.pk,
        detail={"group": instance.name, "action": action.removeprefix("post_"), "permission_ids": sorted(pk_set or [])},
    )


def _villages(values):
    return {"all_villages": values["all_villages"], "villages": sorted(values["villages"])} if values else None


@receiver(pre_save, sender=VillageAccess)
def remember_villages_before_save(sender, instance, **kwargs):
    instance._audit_before = _villages(VillageAccess.objects.filter(pk=instance.pk).values("all_villages", "villages").first())


@receiver(post_save, sender=VillageAccess)
def on_villages_saved(sender, instance, **kwargs):
    before = getattr(instance, "_audit_before", None) or {"all_villages": False, "villages": []}
    after = _villages({"all_villages": instance.all_villages, "villages": instance.villages})
    if before != after:
        record_event(
            AuditLog.Category.ADMIN,
            "user_village_change",
            object_type="user",
            object_id=instance.user_id,
            detail={"username": instance.user.get_username(), "before": before, "after": after},
        )


@receiver(post_delete, sender=VillageAccess)
def on_villages_deleted(sender, instance, **kwargs):
    record_event(
        AuditLog.Category.ADMIN,
        "user_village_change",
        object_type="user",
        object_id=instance.user_id,
        detail={"before": _villages({"all_villages": instance.all_villages, "villages": instance.villages}), "after": None},
    )
