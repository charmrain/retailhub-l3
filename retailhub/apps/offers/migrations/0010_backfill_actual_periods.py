from datetime import timedelta
import hashlib
import json
from django.db import migrations


def backfill(apps, schema_editor):
    Period = apps.get_model("offers", "OfferPeriod")
    Submission = apps.get_model("offers", "OfferSubmission")
    History = apps.get_model("offers", "LyOffer")
    alias = schema_editor.connection.alias
    def group(start, end, kind="collection", name="", origin=""):
        key = hashlib.sha256(json.dumps([kind, str(start), str(end), name, origin], ensure_ascii=False).encode()).hexdigest()
        return Period.objects.using(alias).get_or_create(key=key, defaults={"kind": kind, "name": name,
            "start_date": start, "end_date": end, "origin": origin})[0]
    for sub in Submission.objects.using(alias).filter(period__isnull=True).iterator():
        # Frozen 2-week baseline: never read the newly configured n to reinterpret history.
        end = sub.valid_until or sub.week_start + timedelta(days=13)
        Submission.objects.using(alias).filter(pk=sub.pk).update(period=group(sub.week_start, end), valid_until=end)
    for h in History.objects.using(alias).filter(period__isnull=True).iterator():
        History.objects.using(alias).filter(pk=h.pk).update(period=group(h.period_start, h.period_end, "history", h.period_name, h.source_file))

class Migration(migrations.Migration):
    dependencies = [("offers", "0009_comparablecomparison_offerperiod_and_more")]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
