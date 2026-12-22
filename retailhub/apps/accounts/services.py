"""Existing role/village operations: manual review and conditional Retail group opening."""
from django.conf import settings
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.access import allowed_villages, allows, can_enter_workbench
from apps.accounts.models import AccessRequest, PopupRole, VillageAccess
from apps.audit.events import record_event
from apps.audit.models import AuditLog
from apps.events.models import POPUP_VILLAGE

OFFER_ROLES = ("retail", "viewer", "admin", "auditor")
ROLES = (*OFFER_ROLES, *PopupRole.values)


def validate_popup_scope(user, villages=(), all_villages=False):
    if all_villages or set(villages) - {POPUP_VILLAGE}:
        raise ValidationError(_("Pop-up access is available only for Suzhou Village (SZV)."))
    if allows(allowed_villages(user), POPUP_VILLAGE):
        return
    # A first-time Pop-up user can receive SZV. An existing Offer scope must stay independent
    # of this approval, including Offer permissions currently dormant for lack of a village.
    existing_scope = VillageAccess.objects.filter(user=user).exists()
    offer_access = any(perm.startswith(("offers.", "pop.")) for perm in user.get_all_permissions())
    if existing_scope or offer_access:
        raise ValidationError(
            _("The account must already have Suzhou village access to add a Pop-up role."),
            code="suzhou_access_required",
        )


@transaction.atomic
def submit_request(user, reason, villages, *, popup_role=""):
    if popup_role:
        if popup_role not in PopupRole.values:
            raise ValidationError(_("Choose a valid Pop-up role."))
        validate_popup_scope(user, villages)
        villages = [POPUP_VILLAGE]
    application, created = AccessRequest.objects.select_for_update().get_or_create(
        user=user, defaults={"reason": reason, "requested_villages": villages,
                             "requested_popup_role": popup_role, "submitted_at": timezone.now()})
    if not created:
        if application.status == AccessRequest.Status.PENDING:
            return application
        application.reason, application.requested_villages = reason, villages
        application.requested_popup_role = popup_role
        application.status = AccessRequest.Status.PENDING
        application.submitted_at = timezone.now()
        application.reviewed_by = application.reviewed_at = None
        application.review_note = ""
        application.save()
    record_event(AuditLog.Category.ADMIN, "access_request_submit", user=user,
                 object_type="access_request", object_id=application.pk,
                 detail={"requested_villages": villages, "requested_popup_role": popup_role})
    return application


@transaction.atomic
def review_request(application_id, reviewer, *, status, role="", villages=(), all_villages=False, note=""):
    if not reviewer.has_perm("accounts.change_accessrequest"):
        raise PermissionDenied
    application = AccessRequest.objects.select_for_update().select_related("user").get(pk=application_id)
    if application.status != AccessRequest.Status.PENDING:
        raise ValidationError("只有待审批的申请可以处理。")
    if status not in {AccessRequest.Status.APPROVED, AccessRequest.Status.REJECTED}:
        raise ValidationError("请选择批准或拒绝。")
    if status == AccessRequest.Status.APPROVED:
        if not application.user.is_active:
            raise ValidationError("账号已停用，请先在用户管理中处理。")
        if role not in ROLES:
            raise ValidationError("批准时请选择角色。")
        if application.requested_popup_role and role not in PopupRole.values:
            raise ValidationError(_("Choose a Pop-up role for this request."))
        if role in PopupRole.values:
            validate_popup_scope(application.user, villages, all_villages)
            villages = [POPUP_VILLAGE]
            if not allows(allowed_villages(application.user), POPUP_VILLAGE):
                VillageAccess.objects.create(user=application.user, villages=villages)
            other_popup_roles = Group.objects.filter(name__in=PopupRole.values).exclude(name=role)
            application.user.groups.remove(*other_popup_roles)
        elif role != "auditor" and not (villages or all_villages):
            raise ValidationError("批准业务角色时请选择购物村或全部购物村。")
        application.user.groups.add(Group.objects.get(name=role))
        if role in {"admin", "auditor"} and not application.user.is_staff:
            application.user.is_staff = True
            application.user.save(update_fields=["is_staff"])
        if role in OFFER_ROLES and role != "auditor":
            VillageAccess.objects.update_or_create(user=application.user,
                defaults={"villages": sorted(set(villages)), "all_villages": all_villages})
    elif not note.strip():
        raise ValidationError("拒绝时请填写处理意见。")
    application.status, application.review_note = status, note.strip()
    application.reviewed_by, application.reviewed_at = reviewer, timezone.now()
    application.save()
    record_event(AuditLog.Category.ADMIN, "access_request_" + status, user=reviewer,
                 object_type="access_request", object_id=application.pk,
                 detail={"applicant_id": application.user_id, "role": role if status == "approved" else "",
                         "villages": sorted(set(villages)) if status == "approved" else [],
                         "all_villages": bool(all_villages) if status == "approved" else False, "note": note.strip()})
    return application


@transaction.atomic
def auto_grant_retail_access(user, member_of):
    """Open access once needed; never synchronize, revoke or expand authorized users."""
    if not user.is_active or user.is_staff or user.is_superuser or can_enter_workbench(user):
        return []
    memberships = {dn.casefold() for dn in member_of}
    villages = sorted({village for dn, village in settings.LDAP_RETAIL_GROUP_VILLAGES.items() if dn.casefold() in memberships})
    if not villages:
        return []
    user.groups.add(Group.objects.get(name="retail"))
    access, _ = VillageAccess.objects.get_or_create(user=user, defaults={"villages": villages})
    merged = sorted(set(access.villages) | set(villages))
    if access.villages != merged:
        access.villages = merged
        access.save(update_fields=["villages"])
    AccessRequest.objects.filter(user=user, status=AccessRequest.Status.PENDING, requested_popup_role="").update(
        status=AccessRequest.Status.APPROVED, reviewed_by=None, reviewed_at=timezone.now(),
        review_note="已按 Retail 邮件组自动开通（" + "、".join(villages) + "）。")
    # Eligibility may already have cached negative permissions on this same instance.
    for name in ("_perm_cache", "_user_perm_cache", "_group_perm_cache", "_allowed_villages"):
        user.__dict__.pop(name, None)
    user._state.fields_cache.pop("village_access", None)
    return villages
