from django.urls import path

from apps.accounts import views

app_name = "accounts"
urlpatterns = [path("access/", views.access_request, name="access_request")]
