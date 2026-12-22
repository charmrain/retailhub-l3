from django.urls import path

from apps.offers import views

app_name = "offers"

urlpatterns = [
    path("review/", views.review_list, name="review"),
    path("review/export", views.review_export, name="review_export"),
    path("review/<int:offer_id>/confirm", views.confirm, name="confirm"),
]
