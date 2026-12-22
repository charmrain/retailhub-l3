from datetime import date, datetime
from decimal import Decimal

import pymssql
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.stores import dwh
from apps.stores.models import RETAIL_LEASE_TYPE, Store
from apps.stores.tests.test_sync import GOLDEN_GOOSE, write_csv

PASSWORD = "not-the-real-one"

# A row as pymssql returns it: dates as datetime, sizes as numbers, NULL as None.
DWH_ROW = {
    "LeaseID": "GGOOH3",
    "VillageID": "SH1",
    "LeaseType": "Retail",
    "JDELeaseNumber": 10300312,
    "JDEUnitNumber": "P1",
    "UnitNumber_new": "22-101",
    "StoreOpenDate": datetime(2025, 8, 1),
    "StoreCloseDate": date(2029, 12, 14),
    "UnitSizeOut": Decimal("125"),
    "BrandName": "Golden Goose",
    "ContractType": "新签new",
    "BrandGroup": None,
    "Segment": "Footwear",
    "RetailManager": "RM One",
    "Brand_Identity": "15669",
    "brand_logo": "https://static.example/logos/15669.png",
}
SZ_ROW = {**DWH_ROW, "LeaseID": "ERDOS9", "VillageID": "SZ1", "BrandName": "Erdos", "brand_logo": None}


class FakeCursor:
    def __init__(self, rows, error=None):
        self.rows, self.error, self.queries = rows, error, []

    def execute(self, query, params=None):
        self.queries.append(query if params is None else (query, params))
        if self.error:
            raise self.error

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return {"version": "Microsoft SQL Server 2019 (RTM) - 15.0.2000.5 (X64)\n\tSep 24 2019"}


class FakeConnection:
    def __init__(self, rows=(), error=None):
        self.cursor_ = FakeCursor(list(rows), error)
        self.closed = False

    def cursor(self):
        return self.cursor_

    def close(self):
        self.closed = True


@pytest.fixture
def dwh_settings(settings):
    settings.DWH_HOST = "dwh.example"
    settings.DWH_PORT = 1433
    settings.DWH_DATABASE = "DW_DM"
    settings.DWH_USER = "retailhub_ro"
    settings.DWH_PASSWORD = PASSWORD
    return settings


@pytest.fixture
def fake_dwh(dwh_settings, monkeypatch):
    """The DWH answers with DWH_ROW and SZ_ROW; .calls keeps the connect arguments."""
    connection = FakeConnection([DWH_ROW, SZ_ROW])
    connection.calls = []

    def connect(**kwargs):
        connection.calls.append(kwargs)
        return connection

    monkeypatch.setattr(dwh.pymssql, "connect", connect)
    return connection


def test_rows_come_back_as_text_like_a_csv(fake_dwh):
    rows = dwh.fetch_stores()

    assert rows[0]["StoreOpenDate"] == "2025-08-01"
    assert rows[0]["StoreCloseDate"] == "2029-12-14"
    assert rows[0]["UnitSizeOut"] == "125"
    assert rows[0]["JDELeaseNumber"] == "10300312"
    assert rows[0]["BrandGroup"] == ""
    assert fake_dwh.closed is True
    assert fake_dwh.cursor_.queries == [dwh.STORE_QUERY]


def test_business_calendar_uses_date_dimension_business_year_and_bound_parameters(monkeypatch):
    conn = FakeConnection([
        {"calendar_date": date(2026, 12, 28), "WeekYear": 2027, "WeekNum": 1},
        {"calendar_date": date(2027, 1, 4), "WeekYear": 2027, "WeekNum": 2},
    ])
    monkeypatch.setattr(dwh, "connect", lambda: conn)
    first, last = date(2026, 12, 28), date(2027, 1, 10)
    assert dwh.fetch_calendar_days(first, last) == [
        {"calendar_date": "2026-12-28", "WeekYear": "2027", "WeekNum": "1"},
        {"calendar_date": "2027-01-04", "WeekYear": "2027", "WeekNum": "2"},
    ]
    [(sql, params)] = conn.cursor_.queries
    assert "WeekYear, WeekNum" in sql and "WHERE [Date] >= %s AND [Date] <= %s" in sql
    assert params == (first, last) and conn.closed


def test_connects_with_the_configured_account(fake_dwh):
    dwh.fetch_stores()

    call = fake_dwh.calls[0]
    assert (call["server"], call["port"], call["database"], call["user"]) == ("dwh.example", 1433, "DW_DM", "retailhub_ro")
    assert call["as_dict"] is True


def test_the_store_query_only_reads():
    query = dwh.STORE_QUERY.upper()
    assert query.lstrip().startswith("SELECT")
    assert not any(word in query.split() for word in ("INSERT", "UPDATE", "DELETE", "MERGE", "DROP", "EXEC"))


def test_the_store_query_keeps_retail_leases_and_brand_records_in_use():
    # Retail's rules: no F&B or Service leases; logos only from brand records with status 1
    query = " ".join(dwh.STORE_QUERY.split())
    assert f"WHERE a.LeaseType = '{RETAIL_LEASE_TYPE}'" in query
    assert "WHERE [status] = 1 AND brand_logo IS NOT NULL" in query


def test_connect_needs_the_settings():
    with pytest.raises(dwh.DwhError, match="DWH_HOST"):
        dwh.connect()


def test_connection_errors_are_readable_and_never_show_the_password(dwh_settings, monkeypatch):
    def refuse(**kwargs):
        raise pymssql.OperationalError(
            (20009, b"DB-Lib error message 20009, severity 9:\nUnable to connect: Adaptive Server is unavailable\n")
        )

    monkeypatch.setattr(dwh.pymssql, "connect", refuse)

    with pytest.raises(dwh.DwhError) as error:
        dwh.connect()
    message = str(error.value)
    assert "dwh.example:1433" in message
    assert "Unable to connect" in message and "20009" in message
    assert "检查 DWH_HOST" in message  # what to do about it
    assert PASSWORD not in message


def test_an_account_that_must_change_its_password_says_so(dwh_settings, monkeypatch):
    def refuse(**kwargs):
        raise pymssql.OperationalError(
            (18488, b"Login failed for user 'retailhub_ro'.  Reason: The password of the account must be changed."
             b"DB-Lib error message 20018, severity 14:\nGeneral SQL Server error: Check messages from the SQL Server\n")
        )

    monkeypatch.setattr(dwh.pymssql, "connect", refuse)

    with pytest.raises(dwh.DwhError) as error:
        dwh.connect()
    assert "must be changed. DB-Lib error message 20018" in str(error.value)
    assert "CHECK_EXPIRATION = OFF" in str(error.value)


def test_query_errors_are_reported_and_the_connection_closed(dwh_settings):
    connection = FakeConnection(error=pymssql.ProgrammingError((208, b"Invalid object name 'DW_DM.dbo.D_DIM_Lease'.")))

    with pytest.raises(dwh.DwhError, match="Invalid object name"):
        dwh.fetch(dwh.STORE_QUERY, connection=connection)
    assert connection.closed is True


@pytest.mark.django_db
def test_sync_command_reads_the_dwh_when_it_is_configured(fake_dwh, capsys):
    call_command("sync_stores")

    store = Store.objects.get(lease_id="GGOOH3")
    assert store.village_id == "SHV"  # DWH_VILLAGE_CODES: SH1 -> SHV
    assert store.open_date == date(2025, 8, 1)
    assert Store.objects.get(lease_id="ERDOS9").village_id == "SZV"
    assert "DWH dwh.example:1433/DW_DM" in capsys.readouterr().out


@pytest.mark.django_db
def test_csv_option_wins_over_the_dwh(dwh_settings, monkeypatch, tmp_path):
    monkeypatch.setattr(dwh.pymssql, "connect", lambda **kwargs: pytest.fail("should read the CSV"))

    call_command("sync_stores", csv=str(write_csv(tmp_path / "stores.csv", rows=[GOLDEN_GOOSE])))

    assert Store.objects.filter(lease_id="GGOOH3").exists()


@pytest.mark.django_db
def test_sync_command_reports_a_dwh_failure(dwh_settings, monkeypatch):
    def refuse(**kwargs):
        raise pymssql.OperationalError((18456, b"Login failed for user 'retailhub_ro'."))

    monkeypatch.setattr(dwh.pymssql, "connect", refuse)

    with pytest.raises(CommandError, match="Login failed"):
        call_command("sync_stores")


@pytest.mark.django_db
def test_dry_run_writes_nothing(fake_dwh, capsys):
    call_command("sync_stores", dry_run=True)

    assert Store.objects.count() == 0
    out = capsys.readouterr().out
    assert "试运行，没有写入" in out and "新增 2" in out


@pytest.mark.django_db
def test_check_dwh_counts_what_the_store_query_returns(fake_dwh, capsys):
    fake_dwh.cursor_.rows = [DWH_ROW, SZ_ROW, {**SZ_ROW, "VillageID": "XX1", "LeaseID": "OTHER1"}, DWH_ROW]

    call_command("check_dwh")

    out = capsys.readouterr().out
    assert "SQL Server 2019" in out
    assert "返回 4 行" in out
    assert "SH1 → SHV 2" in out and "SZ1 → SZV 1" in out
    assert "XX1（不在 DWH_VILLAGE_CODES 里" in out
    assert "有品牌 Logo 地址的 2 行" in out
    assert "1 个 LeaseID 出现不止一次" in out
    assert PASSWORD not in out


def test_check_dwh_without_settings():
    with pytest.raises(CommandError, match="没有配置 DWH"):
        call_command("check_dwh")
