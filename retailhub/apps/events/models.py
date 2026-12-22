from django.conf import settings
from django.db import models


POPUP_VILLAGE = "SZV"


class Unit(models.TextChoices):
    M51 = "M5.1", "M5.1"
    M52 = "M5.2", "M5.2"
    M12 = "M1.2", "M1.2"


UNIT_SELECTIONS = {
    **{unit.value: (unit,) for unit in Unit},
    "M5.1+M5.2": (Unit.M51, Unit.M52),
}


class Booking(models.Model):
    class Status(models.TextChoices):
        PENDING = "tbc", "TBC"
        CONFIRMED = "confirmed", "Confirmed"
        WAITLIST = "waitlist", "Waitlist"

    week = models.ForeignKey("stores.BusinessCalendarWeek", on_delete=models.PROTECT)
    brand = models.CharField(max_length=200)
    lease_id = models.CharField(max_length=32, blank=True)
    status = models.CharField(max_length=12, choices=Status, default=Status.PENDING)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    contract_signed = models.BooleanField(default=False)
    sales_target = models.PositiveIntegerField(null=True, blank=True)
    footfall_target = models.PositiveIntegerField(null=True, blank=True)
    stock = models.PositiveIntegerField(null=True, blank=True)
    stock_value = models.PositiveIntegerField(null=True, blank=True)
    discount_range = models.CharField(max_length=100, blank=True)
    average_discount = models.PositiveSmallIntegerField(null=True, blank=True)
    merchandise_file = models.FileField(upload_to="popup_merchandise/%Y/%m/", max_length=255, blank=True)
    merchandise_filename = models.CharField(max_length=255, blank=True)
    check_in = models.DateTimeField(null=True, blank=True)
    check_out = models.DateTimeField(null=True, blank=True)
    vinyl = models.BooleanField(default=False)
    part_time_support = models.BooleanField(default=False)
    furniture = models.BooleanField(default=False)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ("created_at", "pk")
        permissions = [("approve_booking", "Can approve Pop-up bookings")]

    @property
    def unit_label(self):
        return " + ".join(sorted(unit.code for unit in self.units.all()))

    @property
    def slot_key(self):
        return f"{self.week_id.isoformat()} {self.unit_label}"


class BookingUnit(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="units")
    code = models.CharField(max_length=4, choices=Unit)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["booking", "code"], name="events_unique_booking_unit")]
