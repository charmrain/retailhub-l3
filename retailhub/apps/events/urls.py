from django.urls import path

from . import views


app_name = "events"
urlpatterns = [
    path("pop-up/", views.calendar, name="calendar"),
    path("pop-up/download/", views.download_calendar, name="download"),
    path("pop-up/request/<str:monday>/<str:unit>/", views.request_booking, name="request"),
    path("pop-up/booking/<int:pk>/", views.booking_detail, name="detail"),
    path("pop-up/booking/<int:pk>/edit/", views.edit_booking, name="edit"),
    path("pop-up/booking/<int:pk>/merchandise/", views.merchandise_download, name="merchandise"),
    path("pop-up/booking/<int:pk>/resubmit/", views.resubmit_booking, name="resubmit"),
    path("pop-up/booking/<int:pk>/waitlist/", views.move_to_waitlist, name="waitlist"),
    path("pop-up/booking/<int:pk>/delete-waitlisted/", views.delete_from_waitlist, name="delete_waitlisted"),
    path("pop-up/booking/<int:pk>/approve/", views.approve, name="approve"),
    path("pop-up/booking/<int:pk>/contract/", views.contract, name="contract"),
]
