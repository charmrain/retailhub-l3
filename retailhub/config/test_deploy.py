"""deploy/crontab: the scheduled jobs (system design 10), run by supercronic in production."""

from pathlib import Path

from django.conf import settings
from django.core.management import get_commands

CRONTAB = Path(settings.BASE_DIR) / "deploy" / "crontab"


def jobs():
    """{management command: schedule} for each job line."""
    result = {}
    for line in CRONTAB.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split()
        assert fields[5:7] == ["python", "manage.py"], line
        result[fields[7]] = " ".join(fields[:5])
    return result


def test_every_job_is_a_management_command():
    assert set(jobs()) <= set(get_commands())


def test_schedule_matches_the_design():
    assert jobs() == {
        "sync_offers": "*/15 * * * *",
        "process_offers": "5,20,35,50 * * * *",
        "reconcile_offers": "30 2 * * *",
        "sync_stores": "0 3 * * *",
        "export_audit_log": "0 1 * * *",
        "purge_audit_log": "30 4 1 * *",
    }


def test_only_native_sync_cron_entries_are_marked_as_scheduled():
    lines = CRONTAB.read_text(encoding="utf-8").splitlines()
    sync = next(line for line in lines if line.startswith("*/15 "))
    replay = next(line for line in lines if "manage.py reconcile_offers" in line)
    assert sync.endswith("sync_offers --trigger scheduled")
    assert replay.endswith("reconcile_offers --trigger scheduled")
