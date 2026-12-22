import time
import uuid

from django.conf import settings
from django.urls import reverse

from apps.audit.events import record_event, reset_current_request, set_current_request
from apps.audit.models import AuditLog


class AuditMiddleware:
    """Records every request that reaches the server (system design 13.1).

    Only server-side requests are recorded; clicks that never leave the browser
    carry no data access. Login and logout POSTs are skipped here because the
    auth signals record them with more context.
    """

    def __init__(self, get_response):
        self.get_response = get_response
        self._auth_paths = None

    def __call__(self, request):
        request.request_id = uuid.uuid4().hex
        token = set_current_request(request)
        started = time.monotonic()
        if request.COOKIES.get(settings.SESSION_COOKIE_NAME) and not request.user.is_authenticated:
            # The browser still sends a session cookie but the session is gone: it timed out.
            # Django drops the stale cookie on this response, so this is recorded once.
            record_event(AuditLog.Category.AUTH, "session_expired", request=request, required=False)
        try:
            response = self.get_response(request)
        finally:
            reset_current_request(token)
        response["X-Request-ID"] = request.request_id
        if self._should_record(request):
            self._record(request, response, int((time.monotonic() - started) * 1000))
        return response

    def _should_record(self, request):
        if request.path.startswith(settings.AUDIT_EXCLUDED_PATH_PREFIXES):
            return False
        if self._auth_paths is None:
            self._auth_paths = {reverse("login"), reverse("logout")}
        return not (request.method == "POST" and request.path in self._auth_paths)

    def _record(self, request, response, duration_ms):
        match = getattr(request, "resolver_match", None)
        view_name = match.view_name if match else ""
        if view_name.startswith("admin:audit_auditlog"):
            category, event_type = AuditLog.Category.ADMIN, "audit_log_view"
        elif request.method in ("GET", "HEAD"):
            category, event_type = AuditLog.Category.VIEW, "page_view"
        else:
            category, event_type = AuditLog.Category.CHANGE, "form_submit"

        status = response.status_code
        if status in (401, 403):
            result = AuditLog.Result.DENIED
        elif status >= 500:
            result = AuditLog.Result.ERROR
        else:
            result = AuditLog.Result.SUCCESS

        record_event(
            category,
            event_type,
            request=request,
            result=result,
            status_code=status,
            duration_ms=duration_ms,
            required=False,
        )
