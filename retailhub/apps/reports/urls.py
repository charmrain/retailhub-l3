from django.urls import path

from apps.reports import views

app_name = "reports"

urlpatterns = [
    path("compare/<int:run_id>/status/", views.compare_status, name="compare_status"),
    path("compare/", views.compare_selected, name="compare"),
    path("overview/", views.overview_page, name="overview"),
    path("overview/export", views.overview_export, name="overview_export"),
]
