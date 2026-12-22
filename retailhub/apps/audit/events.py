"""Writing audit records.

Use record_event() in views for exports, downloads, data changes and admin
actions. It fails closed by default: if the record can't be written it raises,
so the action itself doesn't happen without a trace. Page views are recorded
by AuditMiddleware with required=False, so a logging problem never blocks a page.
"""

import hashlib
import ipaddress
import logging
from contextvars import ContextVar

from django.conf import settings
from django.db import transaction

from apps.audit.models import AuditLog

logger = logging.getLogger(__name__)

AUDITOR_GROUP = "auditor"
SENSITIVE_PARAM_PARTS = ("password", "passwd", "token", "secret", "key", "csrf", "session")
MAX_PARAM_LENGTH = 200

_current_request = ContextVar("audit_current_request", default=None)


class AuditWriteError(Exception):
    """The audit record could not be written, so the action must not go ahead."""


def current_request():
    return _current_request.get()


def set_current_request(request):
    return _current_request.set(request)


def reset_current_request(token):
    _current_request.reset(token)


def is_auditor(user):
    return bool(user and user.is_active and user.groups.filter(name=AUDITOR_GROUP).exists())


def client_ip(request):
    if settings.AUDIT_TRUST_PROXY_HEADERS:
        value = request.META.get("HTTP_X_REAL_IP", "")
    else:
        value = request.META.get("REMOTE_ADDR", "")
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def clean_params(query_dict):
    """Query parameters without anything that looks like a credential."""
    cleaned = {}
    for key in query_dict:
        if any(part in key.lower() for part in SENSITIVE_PARAM_PARTS):
            continue
        values = [value[:MAX_PARAM_LENGTH] for value in query_dict.getlist(key)]
        cleaned[key] = values[0] if len(values) == 1 else values
    return cleaned


def _user_fields(user):
    if user is None or not user.is_authenticated:
        return {}
    return {
        "user_id": user.pk,
        "username": user.get_username(),
        "user_groups": sorted(user.groups.values_list("name", flat=True)),
    }


def _request_fields(request):
    session = getattr(request, "session", None)
    session_key = session.session_key if session is not None else None
    match = getattr(request, "resolver_match", None)
    return {
        "session_hash": hashlib.sha256(session_key.encode()).hexdigest()[:32] if session_key else "",
        "ip": client_ip(request),
        "user_agent": request.META.get("HTTP_USER_AGENT", "")[:512],
        "method": request.method or "",
        "path": request.path[:1024],
        "view_name": (match.view_name if match else "")[:200],
        "params": clean_params(request.GET),
        "request_id": getattr(request, "request_id", ""),
        **_user_fields(getattr(request, "user", None)),
    }


def record_event(
    category,
    event_type,
    *,
    request=None,
    user=None,
    username="",
    object_type="",
    object_id="",
    detail=None,
    result=AuditLog.Result.SUCCESS,
    status_code=None,
    duration_ms=None,
    required=True,
):
    """Write one audit record. `request` defaults to the request being handled, if any."""
    request = request if request is not None else current_request()
    fields = _request_fields(request) if request is not None else {}
    if user is not None:
        fields.update(_user_fields(user))
    if username and not fields.get("username"):
        fields["username"] = username[:150]
    fields.update(
        category=category,
        event_type=event_type,
        object_type=object_type,
        object_id=str(object_id)[:64],
        detail=detail or {},
        result=result,
        status_code=status_code,
        duration_ms=duration_ms,
    )
    try:
        # A savepoint, so a failed write doesn't break the caller's transaction when it is tolerated.
        with transaction.atomic():
            return AuditLog.objects.create(**fields)
    except Exception as exc:
        if required:
            raise AuditWriteError(f"Could not write audit record {category}/{event_type}") from exc
        logger.exception("Audit record not written: %s/%s %s", category, event_type, fields.get("path", ""))
        return None
