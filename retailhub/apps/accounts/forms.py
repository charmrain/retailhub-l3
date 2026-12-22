from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.accounts.access import village_choices
from apps.accounts.models import PopupRole
from apps.accounts.services import validate_popup_scope


class RetailHubAuthenticationForm(AuthenticationForm):
    def get_invalid_login_error(self):
        if getattr(self.request, "ldap_unavailable", False):
            return ValidationError(_("Corporate sign-in is temporarily unavailable. Please try again later."), code="ldap_unavailable")
        return super().get_invalid_login_error()


class AccessRequestForm(forms.Form):
    popup_role = forms.ChoiceField(
        label=_("Pop-up role"), choices=[("", _("Offer / existing workbench access")), *PopupRole.choices],
        required=False, help_text=_("Pop-up is available for Suzhou Village only."),
    )
    reason = forms.CharField(label=_("Reason for access"), max_length=1000, widget=forms.Textarea(attrs={"rows": 4}))
    villages = forms.MultipleChoiceField(label=_("Requested villages"), required=False, widget=forms.CheckboxSelectMultiple)

    def __init__(self, *args, user, popup_only=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if popup_only:
            self.fields["popup_role"].required = True
            self.fields["popup_role"].choices = [("", _("Choose a Pop-up role")), *PopupRole.choices]
            del self.fields["villages"]
        else:
            self.fields["villages"].choices = village_choices()

    def clean(self):
        data = super().clean()
        if data.get("popup_role"):
            try:
                validate_popup_scope(self.user, data.get("villages", []))
            except ValidationError as error:
                self.add_error("popup_role", error)
        return data
