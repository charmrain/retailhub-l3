from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("events", "0002_booking_lease_id")]

    operations = [
        migrations.AddField(
            model_name="booking",
            name="merchandise_file",
            field=models.FileField(blank=True, max_length=255, upload_to="popup_merchandise/%Y/%m/"),
        ),
        migrations.AddField(
            model_name="booking",
            name="merchandise_filename",
            field=models.CharField(blank=True, max_length=255),
        ),
    ]
