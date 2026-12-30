import json
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from django import forms
from django.core.files.uploadedfile import UploadedFile
from django.core.signing import Signer

from apps.stores.models import Store

from .models import Booking, MerchandiseSplit, POPUP_VILLAGE, Unit


CHOICES = [
    ("M5.1", "M5.1"), ("M5.2", "M5.2"), ("M1.2", "M1.2"), ("M5.1+M5.2", "M5.1 + M5.2"),
]
MERCHANDISE_MAX_BYTES = 50_000_000
MERCHANDISE_EXTENSIONS = (".xlsx", ".xls")


class BookingMoveForm(forms.Form):
    week = forms.DateField(input_formats=["%Y-%m-%d"])
    unit = forms.ChoiceField(choices=Unit.choices)
    source_slot = forms.CharField(max_length=64, required=False)
    source_status = forms.ChoiceField(choices=Booking.Status.choices, required=False)


class BookingExportForm(forms.Form):
    from_week = forms.TypedChoiceField(label="From week", coerce=date.fromisoformat)
    to_week = forms.TypedChoiceField(label="To week", coerce=date.fromisoformat)
    venues = forms.MultipleChoiceField(
        choices=Unit.choices, widget=forms.CheckboxSelectMultiple,
        error_messages={"required": "Select at least one venue."},
    )
    include_waitlist = forms.BooleanField(label="Include waitlist", required=False)
    status = forms.ChoiceField(
        choices=[("confirmed", "Confirmed only"), ("all", "All (TBC + Confirmed)")],
        widget=forms.RadioSelect,
    )

    def __init__(self, *args, weeks, **kwargs):
        super().__init__(*args, **kwargs)
        choices = []
        for week in weeks:
            start = week.monday
            end = start + timedelta(days=6)
            span = f"{start.month}/{start.day}–{end.month}/{end.day}"
            choices.append((start.isoformat(), f"Week {week.week_number} ({span}) · {week.week_year}"))
        for name in ("from_week", "to_week"):
            self.fields[name].choices = choices

    def clean(self):
        data = super().clean()
        start, end = data.get("from_week"), data.get("to_week")
        if start and end and start > end:
            self.add_error("to_week", "To week must be the same as or later than From week.")
        return data


class DiscountRangeWidget(forms.MultiWidget):
    template_name = "events/discount_range_widget.html"

    def __init__(self):
        super().__init__({
            "low": forms.NumberInput(attrs={"min": 0, "max": 100, "aria-label": "Minimum discount percent off"}),
            "high": forms.NumberInput(attrs={"min": 0, "max": 100, "aria-label": "Maximum discount percent off"}),
        })

    def decompress(self, value):
        match = re.fullmatch(r"([0-9]{1,3})\s*%?\s*[-–]\s*([0-9]{1,3})\s*%\s*off", value or "", re.I)
        return list(match.groups()) if match else [None, None]


class DiscountRangeField(forms.MultiValueField):
    def __init__(self):
        super().__init__(
            fields=[forms.IntegerField(min_value=0, max_value=100) for _ in range(2)],
            required=False, require_all_fields=False, widget=DiscountRangeWidget(),
            label="Discount Range",
        )

    def compress(self, values):
        if not values:
            return ""
        low, high = values
        if low > high:
            raise forms.ValidationError("The minimum discount must be at most the maximum discount.")
        return f"{low}%–{high}% off"


class MerchandiseBreakdownField(forms.JSONField):
    row_fields = {
        "group": forms.CharField(max_length=100),
        "stock": forms.IntegerField(min_value=0, max_value=2147483647, required=False),
        "stock_pct": forms.DecimalField(min_value=0, max_value=100, max_digits=5, decimal_places=2, required=False),
        "skus": forms.IntegerField(min_value=0, max_value=2147483647, required=False),
        "aur": forms.DecimalField(min_value=0, max_digits=12, decimal_places=2, required=False),
    }

    def to_python(self, value):
        data = super().to_python(value)
        if data is None:
            return []
        if not isinstance(data, list):
            raise forms.ValidationError("Enter a valid merchandise breakdown.")
        breakdowns = []
        for section in data:
            if not isinstance(section, dict) or section.get("split") not in MerchandiseSplit.values:
                raise forms.ValidationError("Choose Category, Gender, Discount or Season for each breakdown.")
            rows = section.get("rows")
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise forms.ValidationError("Enter valid merchandise rows.")
            cleaned = []
            for index, row in enumerate(rows, 1):
                if all(row.get(key) in (None, "") for key in self.row_fields):
                    continue
                try:
                    values = {key: field.clean(row.get(key)) for key, field in self.row_fields.items()}
                except forms.ValidationError as error:
                    label = MerchandiseSplit(section["split"]).label
                    raise forms.ValidationError(f"{label}, row {index}: {' '.join(error.messages)}") from None
                for key in ("stock_pct", "aur"):
                    if values[key] is not None:
                        values[key] = format(values[key].quantize(Decimal("0.01")), "f")
                cleaned.append(values)
            if cleaned:
                breakdowns.append({"split": section["split"], "rows": cleaned})
        return breakdowns


class BookingForm(forms.ModelForm):
    units = forms.ChoiceField(choices=CHOICES, label="Units")
    estimated_sell_through = forms.DecimalField(
        required=False, min_value=0, max_value=100, max_digits=5, decimal_places=2,
        label="Estimated Sell-through (%)",
    )
    discount_range = DiscountRangeField()
    merchandise_breakdown = MerchandiseBreakdownField(required=False, widget=forms.HiddenInput)
    breakdown_choices = MerchandiseSplit.choices
    average_discount = forms.IntegerField(required=False, min_value=0, max_value=100, label="Average discount (%)")

    class Meta:
        model = Booking
        fields = [
            "brand", "lease_id", "units", "sales_target", "footfall_target", "stock", "stock_value",
            "discount_range", "average_discount", "check_in", "check_out",
            "estimated_sell_through", "extra_promotion", "merchandise_breakdown",
            "merchandise_file", "vinyl", "part_time_support", "furniture", "notes",
        ]
        labels = {
            "brand": "Brand name",
            "lease_id": "Lease ID (filling if it exists)",
            "sales_target": "Sales target (RMB)", "footfall_target": "Footfall target",
            "stock": "Total stock (pcs)", "stock_value": "Stock value after discount (RMB)",
            "merchandise_file": "Merchandise List File (optional)",
            "extra_promotion": "Extra Promotion",
            "notes": "Additional notes",
            "vinyl": "Vinyl needed", "part_time_support": "Support PT needed",
            "furniture": "Furniture moving needed",
        }
        widgets = {
            "brand": forms.TextInput(attrs={
                "list": "popup-brand-suggestions", "placeholder": "Type a brand name", "autofocus": True,
            }),
            "check_in": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "check_out": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "merchandise_file": forms.FileInput(attrs={
                "accept": ",".join(MERCHANDISE_EXTENSIONS),
                "data-max-bytes": MERCHANDISE_MAX_BYTES,
                "aria-describedby": "merchandise-upload-help",
            }),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.brand_suggestions = Store.objects.listed().filter(village_id=POPUP_VILLAGE).exclude(brand_name="").order_by(
            "brand_name"
        ).values_list("brand_name", flat=True).distinct()

    @property
    def legacy_discount_range(self):
        value = self.initial.get("discount_range")
        return value if value and self.fields["discount_range"].widget.decompress(value) == [None, None] else ""

    def clean_merchandise_file(self):
        upload = self.cleaned_data["merchandise_file"]
        if not isinstance(upload, UploadedFile):
            return upload
        if upload.size >= MERCHANDISE_MAX_BYTES:
            raise forms.ValidationError("The Excel file must be smaller than 50 MB.")
        extension = Path(upload.name).suffix.lower()
        if extension not in MERCHANDISE_EXTENSIONS:
            raise forms.ValidationError("Choose an Excel file in .xlsx or .xls format.")

        try:
            if extension == ".xlsx":
                # Inspect the archive directory without opening sheet contents or extracting files.
                with ZipFile(upload) as archive:
                    valid = {"[Content_Types].xml", "xl/workbook.xml"}.issubset(archive.namelist())
            else:
                valid = upload.read(8) == bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1")
        except (BadZipFile, UnicodeError):
            valid = False
        finally:
            upload.seek(0)
        if not valid:
            raise forms.ValidationError("This file does not appear to be a valid Excel workbook.")
        return upload

    def clean(self):
        data = super().clean()
        if self.instance.pk and "discount_range" in data and "discount_range" not in self.changed_data:
            data["discount_range"] = self.instance.discount_range
        if data.get("check_in") and data.get("check_out") and data["check_out"] <= data["check_in"]:
            self.add_error("check_out", "Check-out must be after check-in.")
        return data


class BookingEditForm(BookingForm):
    revision = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop("units")
        for name in ("check_in", "check_out"):
            self.fields[name].widget.format = "%Y-%m-%dT%H:%M:%S"
            self.fields[name].widget.attrs["step"] = "1"
        booking = self.instance
        model_fields = [booking._meta.get_field(name) for name in self.fields if name != "revision"]
        state = [booking.pk, booking.slot_key, booking.status, booking.contract_signed]
        state.extend(field.value_to_string(booking) for field in model_fields)
        self.revision = Signer(salt="events.booking_edit").signature(json.dumps(state))
        self.initial["revision"] = self.revision

    def clean(self):
        data = super().clean()
        if data.get("revision") and data["revision"] != self.revision:
            self.add_error(None, "This booking changed while you were editing it. Reopen the edit form and try again.")
        return data
