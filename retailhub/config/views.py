from django.conf import settings
from apps.accounts.access import can_enter_workbench
from apps.events.portal import portal_context
from apps.events.views import can_view_calendar

from django.contrib.auth.decorators import login_required
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect, render

@login_required
def home(request):
    """Open the shared Retail Hub launch page after sign-in."""
    if settings.LDAP_ENABLED and not can_enter_workbench(request.user):
        return redirect("admin:index" if request.user.is_staff else "accounts:access_request")
    return render(request, "home.html", portal_context(request, "home", can_view_calendar(request.user)))


def healthz(request):
    """Liveness check for monitoring: the app is up and the database answers."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return JsonResponse({"status": "ok"})
    except Exception:
        return JsonResponse({"status": "error", "database": "unreachable"}, status=503)
