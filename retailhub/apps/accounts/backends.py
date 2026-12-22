"""Keep Django permissions/session loading; replace only password authentication."""
from time import perf_counter

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.db import IntegrityError, transaction

from apps.accounts.access import can_enter_workbench
from apps.accounts.models import DirectoryIdentity
from apps.accounts.services import auto_grant_retail_access


def get_directory():
    """Load the optional LDAP client only when the AD authentication path uses it."""
    from apps.accounts.directory import get_directory as directory_factory

    return directory_factory()


class RetailHubBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if not settings.LDAP_ENABLED:
            return super().authenticate(request, username=username, password=password, **kwargs)
        if not username or not password:
            return None
        User = get_user_model()
        # Explicit existing emergency administrator, not a fallback after AD rejects a password.
        emergency = User.objects.filter(username=username, is_superuser=True, directory_identity__isnull=True).first()
        if emergency is not None:
            return emergency if emergency.check_password(password) and self.user_can_authenticate(emergency) else None
        from apps.accounts.directory import DirectoryUnavailable, SignInFailed, normalize_account

        started = perf_counter()
        try:
            account = normalize_account(username, settings.LDAP_DOMAIN, settings.LDAP_UPN_SUFFIX)
        except SignInFailed:
            return None
        candidate = User.objects.filter(username__iexact=account.upn).first()
        include_groups = bool(settings.LDAP_RETAIL_GROUP_VILLAGES) and (
            candidate is None or (candidate.is_active and not candidate.is_staff and not can_enter_workbench(candidate)))
        eligibility_ms = (perf_counter() - started) * 1000
        try:
            principal = get_directory().authenticate(username, password, include_groups=include_groups)
        except SignInFailed:
            return None
        except DirectoryUnavailable:
            if request is not None:
                request.ldap_unavailable = True
            return None
        local_started = perf_counter()
        try:
            with transaction.atomic():
                identity = DirectoryIdentity.objects.select_related("user").filter(sid=principal.sid).first()
                if identity is None:
                    # Existing accounts are associated explicitly in User admin, never by short-name guessing.
                    if User.objects.filter(username__iexact=principal.upn).exists():
                        return None
                    user = User(username=principal.upn, email=principal.upn, first_name=principal.display_name[:150])
                    user.set_unusable_password()
                    user.save()
                    DirectoryIdentity.objects.create(user=user, sid=principal.sid)
                else:
                    user = identity.user
                    if not self.user_can_authenticate(user):
                        return None
                    changes = {"username": principal.upn, "email": principal.upn, "first_name": principal.display_name[:150]}
                    fields = []
                    for key, value in changes.items():
                        if getattr(user, key) != value:
                            setattr(user, key, value)
                            fields.append(key)
                    if user.has_usable_password():
                        user.set_unusable_password()
                        fields.append("password")
                    if fields:
                        user.save(update_fields=fields)
                granted_villages = auto_grant_retail_access(user, principal.member_of) if include_groups else []
        except IntegrityError:
            return None
        if request is not None:
            if granted_villages:
                request.retail_auto_grant = {"role": "retail", "villages": granted_villages}
            request.ldap_timings = {**principal.timings, "account_ms": round(eligibility_ms + (perf_counter() - local_started) * 1000, 3),
                                    "backend_ms": round((perf_counter() - started) * 1000, 3)}
        return user
