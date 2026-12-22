import gzip
import hashlib
import json
from datetime import date, datetime, timedelta

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.audit.retention import export_day, months_before

pytestmark = pytest.mark.django_db


def make_record(occurred_at=None, **fields):
    return AuditLog.objects.create(
        category=AuditLog.Category.VIEW,
        event_type="page_view",
        occurred_at=occurred_at or timezone.now(),
        **fields,
    )


def test_update_is_rejected_by_the_database():
    record = make_record(username="someone")
    with pytest.raises(DatabaseError), transaction.atomic():
        AuditLog.objects.filter(pk=record.pk).update(username="someone-else")
    record.refresh_from_db()
    assert record.username == "someone"


def test_recent_records_cannot_be_deleted():
    make_record()
    with pytest.raises(DatabaseError), transaction.atomic():
        AuditLog.objects.all().delete()
    assert AuditLog.objects.count() == 1


def test_postgresql_truncate_trigger():
    if connection.vendor != "postgresql":
        pytest.skip("MySQL TRUNCATE is protected by runtime grants, not row triggers")
    make_record()
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("TRUNCATE audit_auditlog")
    assert AuditLog.objects.count() == 1


def test_purge_deletes_only_records_past_retention():
    now = timezone.now()
    old = make_record(occurred_at=months_before(now, 13))
    kept = make_record(occurred_at=months_before(now, 11))

    call_command("purge_audit_log")

    assert not AuditLog.objects.filter(pk=old.pk).exists()
    assert AuditLog.objects.filter(pk=kept.pk).exists()


@pytest.mark.parametrize(
    "moment, months, expected",
    [
        (datetime(2026, 11, 3, 9, 30), 12, datetime(2025, 11, 3, 9, 30)),
        (datetime(2026, 3, 31), 1, datetime(2026, 2, 28)),
        (datetime(2028, 2, 29), 12, datetime(2027, 2, 28)),
        (datetime(2026, 1, 15), 13, datetime(2024, 12, 15)),
    ],
)
def test_months_before(moment, months, expected):
    assert months_before(moment, months) == expected


def test_export_writes_one_local_day_with_checksum(tmp_path):
    day = date(2026, 11, 2)
    start = timezone.make_aware(datetime(2026, 11, 2))
    make_record(occurred_at=start + timedelta(hours=9), username="in-day", detail={"rows": 12})
    make_record(occurred_at=start - timedelta(seconds=1), username="day-before")
    make_record(occurred_at=start + timedelta(days=1), username="day-after")

    path, count = export_day(day, directory=tmp_path)

    assert count == 1
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle]
    assert rows[0]["username"] == "in-day"
    assert rows[0]["detail"] == {"rows": 12}
    checksum = (tmp_path / f"{path.name}.sha256").read_text(encoding="utf-8").split()[0]
    assert checksum == hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(FileExistsError):
        export_day(day, directory=tmp_path)
