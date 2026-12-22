from django.urls import path

from apps.pop import logo_views

app_name = "logos"

urlpatterns = [
    path("", logo_views.index, name="index"),
    path("brand", logo_views.brand, name="brand"),
    path("batch", logo_views.batch, name="batch"),
    path("batch/confirm", logo_views.batch_confirm, name="batch_confirm"),
    path("pictures/<str:digest>.png", logo_views.picture, name="picture"),
]
