from django.contrib import admin
from django.urls import include, path
from django.views.i18n import JavaScriptCatalog

from apps.events.views import maintain
from apps.offers import dev_mock
from config import views
from apps.accounts.views import RetailHubLoginView

admin.site.index_title = "后台首页"  # the rest of the admin branding is in settings.UNFOLD

urlpatterns = [
    path("", views.home, name="home"),
    path("maintain/", maintain, name="maintain"),
    path("maintain/events/", include("apps.events.urls")),
    path("healthz", views.healthz, name="healthz"),
    path("i18n/", include("django.conf.urls.i18n")),  # set_language: the EN / 中文 switch
    path("i18n/js/", JavaScriptCatalog.as_view(), name="javascript-catalog"),  # gettext() for the page scripts
    path("accounts/login/", RetailHubLoginView.as_view(), name="login"),
    path("accounts/", include("apps.accounts.urls")),
    path("accounts/", include("django.contrib.auth.urls")),
    path("admin/", admin.site.urls),
    path("offers/", include("apps.offers.urls")),
    path("reports/", include("apps.reports.urls")),
    path("pop/", include("apps.pop.urls")),
    path("logos/", include("apps.pop.logo_urls")),
    # Returns 404 unless DEBUG is on; see apps/offers/dev_mock.py
    path("dev/mock-brand-service/api/retailhub/offers", dev_mock.offers, name="dev_mock_brand_service_offers"),
]
