from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import AccessRequest, PopupRole, VillageAccess
from apps.accounts.services import auto_grant_retail_access, review_request, submit_request
from apps.audit.events import AuditWriteError
from apps.audit.models import AuditLog
from apps.events.models import Booking
from apps.stores.models import BusinessCalendarWeek

pytestmark = pytest.mark.django_db


@pytest.fixture
def applicant(django_user_model):
    return django_user_model.objects.create_user(username="employee@offline.invalid")


@pytest.fixture
def reviewer(django_user_model):
    return django_user_model.objects.create_superuser(username="reviewer")


@pytest.fixture
def application(applicant):
    return submit_request(applicant, "Need to review offers", ["SHV"])


def test_application_and_duplicate_submission_do_not_call_ad(client, applicant, monkeypatch):
    no_ad = Mock(side_effect=AssertionError("This request must not authenticate at AD"))
    monkeypatch.setattr("apps.accounts.directory.LdapDirectory.authenticate", no_ad)
    client.force_login(applicant)
    url = reverse("accounts:access_request")
    assert client.get(url).status_code == 200
    for _ in range(2):
        assert client.post(url, {"reason": "Need SHV offers", "villages": ["SHV"]}).status_code == 302
    assert AccessRequest.objects.count() == 1
    assert AuditLog.objects.filter(event_type="access_request_submit").count() == 1
    assert "等待管理员审批" in client.get(url).content.decode()
    no_ad.assert_not_called()
    assert client.get(reverse("offers:review")).status_code == 403


def test_form_requires_reason_and_only_configured_villages(client, applicant):
    client.force_login(applicant)
    url = reverse("accounts:access_request")
    assert client.post(url, {"reason": "", "villages": ["SHV"]}).status_code == 200
    assert client.post(url, {"reason": "Need access", "villages": ["NOT_A_VILLAGE"]}).status_code == 200
    assert not AccessRequest.objects.exists()


def test_sign_in_page_links_to_access_request(client, applicant, settings):
    settings.LDAP_ENABLED = False
    applicant.set_password("fictional-test-password")
    applicant.save(update_fields=["password"])
    applicant.groups.add(Group.objects.get(name="retail"))
    VillageAccess.objects.create(user=applicant, villages=["SZV"])

    login_url = reverse("login")
    request_url = reverse("accounts:access_request")
    page = client.get(login_url)
    assert b"it's really a hub NOW" in page.content
    assert b"<small>OFFERS</small>" not in page.content
    assert f'class="auth-access-link" href="{request_url}"'.encode() in page.content

    sign_in = client.get(request_url, follow=True)
    assert sign_in.request["PATH_INFO"] == login_url
    assert sign_in.context["next"] == request_url
    assert b'class="auth-access-link"' not in sign_in.content
    response = client.post(login_url, {
        "username": applicant.username, "password": "fictional-test-password", "next": request_url,
    }, follow=True)
    assert response.request["PATH_INFO"] == request_url
    assert b'value="popup_booker"' in response.content


def test_approve_sets_real_role_and_village_scope(application, reviewer):
    reviewed = review_request(application.pk, reviewer, status="approved", role="retail", villages=["SHV"])
    assert reviewed.status == "approved" and reviewed.reviewed_by == reviewer
    assert reviewed.user.groups.filter(name="retail").exists()
    assert VillageAccess.objects.get(user=reviewed.user).villages == ["SHV"]
    assert AuditLog.objects.filter(event_type="access_request_approved").exists()


def test_rejection_reason_and_reapplication_keep_audit_history(client, applicant, application, reviewer):
    with pytest.raises(ValidationError):
        review_request(application.pk, reviewer, status="rejected")
    review_request(application.pk, reviewer, status="rejected", note="Please specify a business reason")
    client.force_login(applicant)
    url = reverse("accounts:access_request")
    assert "Please specify a business reason" in client.get(url).content.decode()
    client.post(url, {"reason": "Now assigned to SHV", "villages": ["SHV"]})
    application.refresh_from_db()
    assert application.status == "pending" and application.reviewed_by is None and application.review_note == ""
    assert AccessRequest.objects.count() == 1
    assert AuditLog.objects.filter(event_type="access_request_submit").count() == 2
    assert AuditLog.objects.filter(event_type="access_request_rejected").count() == 1


def test_approval_is_visible_in_existing_session_without_ad(client, settings, applicant, application, reviewer, monkeypatch):
    settings.LDAP_ENABLED = True
    no_ad = Mock(side_effect=AssertionError("No second AD sign-in"))
    monkeypatch.setattr("apps.accounts.directory.LdapDirectory.authenticate", no_ad)
    client.force_login(applicant)
    assert client.get(reverse("home")).url == reverse("accounts:access_request")
    review_request(application.pk, reviewer, status="approved", role="viewer", villages=["SHV"])
    assert client.get(reverse("home")).context["campaign_url"] == reverse("offers:review")
    assert client.get(reverse("offers:review")).status_code == 200
    no_ad.assert_not_called()


def test_role_without_village_and_later_revocation_return_to_application(client, settings, applicant, application, reviewer):
    settings.LDAP_ENABLED = True
    applicant.groups.add(Group.objects.get(name="retail"))
    client.force_login(applicant)
    assert client.get(reverse("home")).url == reverse("accounts:access_request")
    review_request(application.pk, reviewer, status="approved", role="retail", villages=["SHV"])
    applicant.groups.clear()
    assert client.get(reverse("home")).url == reverse("accounts:access_request")
    assert client.post(reverse("accounts:access_request"), {"reason": "Access was removed", "villages": ["SZV"]}).status_code == 302
    application.refresh_from_db()
    assert application.status == "pending"


def test_only_reviewer_can_approve_and_a_review_is_not_replayed(application, applicant, reviewer):
    with pytest.raises(PermissionDenied):
        review_request(application.pk, applicant, status="approved", role="admin", all_villages=True)
    review_request(application.pk, reviewer, status="approved", role="viewer", all_villages=True)
    with pytest.raises(ValidationError):
        review_request(application.pk, reviewer, status="approved", role="admin", all_villages=True)
    assert not applicant.groups.filter(name="admin").exists()


def test_approval_requires_complete_scope_and_active_account(application, applicant, reviewer):
    with pytest.raises(ValidationError):
        review_request(application.pk, reviewer, status="approved", role="retail")
    assert not applicant.groups.exists()
    applicant.is_active = False
    applicant.save()
    with pytest.raises(ValidationError):
        review_request(application.pk, reviewer, status="approved", role="retail", villages=["SHV"])
    application.refresh_from_db()
    assert application.status == "pending"


def test_auditor_is_staff_and_can_open_admin_without_business_villages(client, settings, application, reviewer):
    settings.LDAP_ENABLED = True
    review_request(application.pk, reviewer, status="approved", role="auditor")
    application.user.refresh_from_db()
    assert application.user.is_staff and not VillageAccess.objects.filter(user=application.user).exists()
    client.force_login(application.user)
    assert client.get(reverse("home")).url == reverse("admin:index")


def test_existing_audit_failure_rolls_back_application_and_grants(application, applicant, reviewer, monkeypatch):
    monkeypatch.setattr("apps.accounts.services.record_event", Mock(side_effect=AuditWriteError("offline test")))
    with pytest.raises(AuditWriteError):
        review_request(application.pk, reviewer, status="approved", role="retail", villages=["SHV"])
    application.refresh_from_db()
    assert application.status == "pending" and not applicant.groups.exists()
    assert not VillageAccess.objects.filter(user=applicant).exists()


def test_admin_list_and_approval_form(client, reviewer, application):
    client.force_login(reviewer)
    url = reverse("admin:accounts_accessrequest_change", args=[application.pk])
    assert client.get(reverse("admin:accounts_accessrequest_changelist")).status_code == 200
    content = client.get(url).content.decode()
    assert 'name="role"' in content and 'name="villages"' in content
    response = client.post(url, {"status": "approved", "role": "viewer", "villages": ["SHV"], "review_note": "Approved", "_save": "Save"})
    assert response.status_code == 302
    application.refresh_from_db()
    assert application.status == "approved" and application.reviewed_by_id == reviewer.pk
    assert application.user.groups.filter(name="viewer").exists()
    assert client.get(url).status_code == 200


def test_admin_role_has_application_review_permissions(client, django_user_model, application):
    manager = django_user_model.objects.create_user(username="manager", is_staff=True)
    manager.groups.add(Group.objects.get(name="admin"))
    assert manager.has_perm("accounts.change_accessrequest")
    client.force_login(manager)
    assert client.get(reverse("admin:accounts_accessrequest_changelist")).status_code == 200


def test_ordinary_user_cannot_open_application_admin(client, applicant, application):
    client.force_login(applicant)
    assert client.get(reverse("admin:accounts_accessrequest_change", args=[application.pk])).status_code == 302


def test_admin_rejection_displays_reason_without_granting_role(client, reviewer, applicant, application):
    client.force_login(reviewer)
    url = reverse("admin:accounts_accessrequest_change", args=[application.pk])
    response = client.post(url, {"status": "rejected", "role": "", "review_note": "Please explain the business need", "_save": "Save"})
    assert response.status_code == 302
    application.refresh_from_db()
    assert application.status == "rejected" and not applicant.groups.exists()
    client.force_login(applicant)
    assert "Please explain the business need" in client.get(reverse("accounts:access_request")).content.decode()


@pytest.mark.parametrize("role,can_book,can_approve", [
    (PopupRole.VIEWER, False, False),
    (PopupRole.BOOKER, True, False),
    (PopupRole.APPROVER, True, True),
])
def test_suzhou_offer_user_requests_and_receives_popup_role(client, applicant, reviewer, role, can_book, can_approve):
    applicant.groups.add(Group.objects.get(name="retail"))
    VillageAccess.objects.create(user=applicant, villages=["SZV"])
    client.force_login(applicant)
    request_access = reverse("accounts:access_request")
    assert client.get(request_access).status_code == 200
    assert client.post(request_access, {"reason": "Need calendar access", "popup_role": role}).status_code == 302
    request = AccessRequest.objects.get(user=applicant)
    assert request.requested_popup_role == role and request.requested_villages == ["SZV"]
    assert client.get(reverse("events:calendar")).status_code == 403

    client.force_login(reviewer)
    review_url = reverse("admin:accounts_accessrequest_change", args=[request.pk])
    assert client.get(review_url).context["adminform"].form.initial["role"] == role
    assert client.post(review_url, {"status": "approved", "role": role, "villages": ["SZV"], "_save": "Save"}).status_code == 302
    request.refresh_from_db()
    assert request.status == AccessRequest.Status.APPROVED
    assert set(applicant.groups.values_list("name", flat=True)) == {"retail", role.value}
    assert VillageAccess.objects.get(user=applicant).villages == ["SZV"]
    assert AuditLog.objects.get(event_type="access_request_approved").detail["role"] == role

    today = timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    year, number, _ = monday.isocalendar()
    week = BusinessCalendarWeek.objects.create(monday=monday, week_year=year, week_number=number)
    booking = Booking.objects.create(week=week, requested_by=applicant, brand="Suzhou Pop-up")
    client.force_login(applicant)
    calendar = client.get(reverse("events:calendar"))
    assert calendar.status_code == 200
    assert calendar.context["can_book"] is can_book
    assert calendar.context["can_approve"] is can_approve
    assert client.get(reverse("offers:review")).status_code == 200
    assert client.get(reverse("events:detail", args=[booking.pk])).status_code == 200
    request_booking = reverse("events:request", args=[monday.isoformat(), "M5.1"])
    assert client.post(request_booking, {"brand": "New brand", "units": "M5.1"}).status_code == (302 if can_book else 403)
    for action, payload in (("approve", {}), ("contract", {"signed": "1"})):
        assert client.post(reverse(f"events:{action}", args=[booking.pk]), payload).status_code == (302 if can_approve else 403)
    booking.refresh_from_db()
    assert booking.contract_signed is can_approve


def test_new_popup_only_user_gets_suzhou_without_offer_access(client, applicant, reviewer):
    request = submit_request(applicant, "Need to view the calendar", [], popup_role=PopupRole.VIEWER)
    review_request(request.pk, reviewer, status="approved", role=PopupRole.VIEWER)
    client.force_login(applicant)
    assert client.get(reverse("events:calendar")).status_code == 200
    assert client.get(reverse("offers:review")).status_code == 403


def test_popup_approval_cannot_expand_shanghai_offer_scope(client, applicant, reviewer):
    applicant.groups.add(Group.objects.get(name="retail"))
    VillageAccess.objects.create(user=applicant, villages=["SHV"])
    client.force_login(applicant)
    response = client.post(reverse("accounts:access_request"), {
        "reason": "Need Pop-up access", "popup_role": PopupRole.APPROVER,
    })
    assert response.context["form"].has_error("popup_role", "suzhou_access_required")
    assert not AccessRequest.objects.exists()
    request = submit_request(applicant, "Need to review Offers", ["SHV"])
    with pytest.raises(ValidationError) as denied:
        review_request(request.pk, reviewer, status="approved", role=PopupRole.APPROVER, villages=["SZV"])
    assert denied.value.code == "suzhou_access_required"
    assert VillageAccess.objects.get(user=applicant).villages == ["SHV"]
    assert set(applicant.groups.values_list("name", flat=True)) == {"retail"}


def test_directory_offer_grant_keeps_popup_request_pending(applicant, settings):
    request = submit_request(applicant, "Need to book Pop-ups", [], popup_role=PopupRole.BOOKER)
    directory_group = "CN=Suzhou Retail,OU=Groups,DC=offline,DC=invalid"
    settings.LDAP_RETAIL_GROUP_VILLAGES = {directory_group: "SZV"}
    assert auto_grant_retail_access(applicant, [directory_group]) == ["SZV"]
    request.refresh_from_db()
    assert request.status == AccessRequest.Status.PENDING
    assert set(applicant.groups.values_list("name", flat=True)) == {"retail"}
