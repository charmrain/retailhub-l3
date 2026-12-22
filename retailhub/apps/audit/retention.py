import calendar
import gzip
import hashlib
import json
from datetime import datetime, time, timedelta

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.forms.models import model_to_dict
from django.utils import timezone

from apps.audit.models import AuditLog


def months_before(moment, months):
    """Same day and time `months` earlier, clamped to the month's last day (Mar 31 - 1 month = Feb 28)."""
    month_index = moment.year * 12 + moment.month - 1 - months
    year, month = divmod(month_index, 12)
    day = min(moment.day, calendar.monthrange(year, month + 1)[1])
    return moment.replace(year=year, month=month + 1, day=day)


def retention_cutoff(now=None):
    return months_before(now or timezone.now(), settings.AUDIT_RETENTION_MONTHS)


def export_day(day, directory=None):
    """Write one local-time day of audit records to audit-YYYY-MM-DD.jsonl.gz plus a .sha256 file.

    Returns (path, record count). An existing file is never overwritten: these
    files are the off-site copy, so a second run for the same day leaves it alone.
    """
    directory = directory or settings.AUDIT_EXPORT_DIR
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"audit-{day:%Y-%m-%d}.jsonl.gz"
    if path.exists():
        raise FileExistsError(path)

    start = timezone.make_aware(datetime.combine(day, time.min))
    records = AuditLog.objects.filter(occurred_at__gte=start, occurred_at__lt=start + timedelta(days=1)).order_by("id")
    count = 0
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for record in records.iterator():
            row = model_to_dict(record)
            row["id"] = record.pk
            row["occurred_at"] = record.occurred_at.isoformat()
            handle.write(json.dumps(row, ensure_ascii=False, cls=DjangoJSONEncoder) + "\n")
            count += 1

    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(path.name + ".sha256").write_text(f"{digest}  {path.name}\n", encoding="utf-8")
    return path, count
