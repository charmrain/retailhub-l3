from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.shortcuts import redirect, render
from django.urls import reverse

from apps.accounts.access import can_enter_workbench
from apps.accounts.forms import AccessRequestForm, RetailHubAuthenticationForm
from apps.accounts.models import AccessRequest
from apps.accounts.services import submit_request


class RetailHubLoginView(LoginView):
    authentication_form = RetailHubAuthenticationForm

    def get_success_url(self):
        if settings.LDAP_ENABLED and not can_enter_workbench(self.request.user):
            return reverse("admin:index" if self.request.user.is_staff else "accounts:access_request")
        return super().get_success_url()

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), "ldap_enabled": settings.LDAP_ENABLED}


@login_required
def access_request(request):
    has_workbench = can_enter_workbench(request.user)
    if request.user.is_staff and not has_workbench:
        return redirect("admin:index")
    application = AccessRequest.objects.filter(user=request.user).first()
    pending = application is not None and application.status == AccessRequest.Status.PENDING
    initial = {
        "reason": application.reason, "villages": application.requested_villages,
        "popup_role": application.requested_popup_role,
    } if application else None
    form = AccessRequestForm(
        request.POST if request.method == "POST" else None,
        initial=initial, user=request.user, popup_only=has_workbench,
    )
    if request.method == "POST":
        if pending:
            return redirect("accounts:access_request")
        if form.is_valid():
            submit_request(
                request.user, form.cleaned_data["reason"], form.cleaned_data.get("villages", []),
                popup_role=form.cleaned_data["popup_role"],
            )
            return redirect("accounts:access_request")
    return render(request, "accounts/access_request.html", {
        "application": application, "pending": pending, "form": form, "has_workbench": has_workbench,
    })
