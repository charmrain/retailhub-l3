"""Read-only connection to the DWH (SQL Server) for the store master (system design 5.1).

The account only needs SELECT on the two tables in STORE_QUERY. Rows come back as {column: text}, the
same shape as a CSV export of the query, so the DWH and the CSV fallback share one sync (apps/stores/sync.py).
Nothing here writes to the DWH.
"""

from contextlib import closing
from datetime import date, datetime

import pymssql
from django.conf import settings

# Retail leases only (LeaseType 'Retail', models.RETAIL_LEASE_TYPE; no F&B or Service), one row each, with
# the logo URL from the brand table's records in use (status 1). Columns and rules as Retail gave them;
# sync_stores uses LeaseID, VillageID, LeaseType, JDEUnitNumber, BrandName, Segment, RetailManager and
# the open/close dates, and passes the rest along.
# Should one identity ever have two records in use with different logos, the lease would repeat and its
# logo change from day to day. So take one: a record with a logo, is_show 1 (shown in the mini program)
# first, then the most recently updated. Until that happens this gives the same rows as Retail's query.
# The logo URL itself is no longer used: POP logos are kept by brand in Retail Hub (system design 5.12),
# the DWH's pictures being too small to print well. The query stays as Retail gave it.
STORE_QUERY = """
SELECT
    a.LeaseID,
    a.VillageID,
    a.LeaseType,
    a.JDELeaseNumber,
    a.JDEUnitNumber,
    a.UnitNumber_new,
    a.StoreOpenDate,
    a.StoreCloseDate,
    a.UnitSizeOut,
    a.BrandName,
    a.ContractType,
    a.BrandGroup,
    a.InternationalPosition,
    a.MarketPosition,
    a.Department,
    a.Segment,
    a.RetailManager,
    a.BrandFamilayGroup,
    a.Lease_COOP,
    a.DriverBrand,
    a.Brand_Identity,
    a.phase,
    b.brand_logo
FROM DW_DM.dbo.D_DIM_Lease a
LEFT JOIN (
    SELECT
        [identity],
        brand_logo,
        ROW_NUMBER() OVER (
            PARTITION BY [identity]
            ORDER BY CASE WHEN is_show = 1 THEN 0 ELSE 1 END, updated_at DESC, id DESC
        ) AS pick
    FROM DW_STG.dbo.dim_stg_dcs_brand
    WHERE [status] = 1 AND brand_logo IS NOT NULL AND brand_logo <> ''
) b
    ON a.Brand_Identity = b.[identity] AND b.pick = 1
WHERE a.LeaseType = 'Retail'
"""


# What to do about the errors people actually run into, by SQL Server / DB-Lib error number.
HINTS = {
    18456: "用户名或密码不对，或者这个账号没有登录权限",
    18487: "账号的密码已过期，请 DBA 重设密码，并关闭这个账号的密码过期（CHECK_EXPIRATION = OFF）",
    18488: (
        "账号要求先改密码：请 DBA 执行 ALTER LOGIN [账号] WITH PASSWORD = N'新密码', CHECK_EXPIRATION = OFF，"
        "再把新密码填进 .env 的 DWH_PASSWORD"
    ),
    4060: "打不开 DWH_DATABASE 指定的数据库：名字不对，或者账号没有这个库的权限",
    229: "账号没有读取这张表的权限：请 DBA 授予 SELECT",
    208: "找不到表：检查查询里的库名、表名，或账号是否有这个库的权限",
    20009: "连不上服务器：检查 DWH_HOST、DWH_PORT，以及这台机器到 DWH 的网络和防火墙",
}


class DwhError(Exception):
    pass


def configured():
    return bool(settings.DWH_HOST and settings.DWH_USER and settings.DWH_PASSWORD)


def where():
    """The server, for messages. Never includes the account or password."""
    database = f"/{settings.DWH_DATABASE}" if settings.DWH_DATABASE else ""
    return f"{settings.DWH_HOST}:{settings.DWH_PORT}{database}"


def _message(exc):
    """pymssql packs (code, b'DB-Lib message ...') into its errors; make that one readable line."""
    detail = exc.args[0] if exc.args else exc
    if isinstance(detail, tuple) and len(detail) == 2:
        code, text = detail
        text = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
        text = text.replace("DB-Lib error message", "\nDB-Lib error message")  # SQL Server runs them together
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        hint = f"\n→ {HINTS[code]}" if code in HINTS else ""
        return f"{' '.join(lines)}（错误码 {code}）{hint}"
    return str(detail)


def connect():
    if not configured():
        raise DwhError("没有配置 DWH：在 .env 里设置 DWH_HOST、DWH_USER、DWH_PASSWORD")
    try:
        return pymssql.connect(
            server=settings.DWH_HOST,
            port=settings.DWH_PORT,
            user=settings.DWH_USER,
            password=settings.DWH_PASSWORD,
            database=settings.DWH_DATABASE,
            login_timeout=settings.DWH_LOGIN_TIMEOUT_SECONDS,
            timeout=settings.DWH_QUERY_TIMEOUT_SECONDS,
            tds_version=settings.DWH_TDS_VERSION,
            appname="Retail Hub",
            as_dict=True,
        )
    except pymssql.Error as exc:
        raise DwhError(f"连不上 DWH {where()}：{_message(exc)}") from None


def _text(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()


def fetch(query, connection=None, *, params=None):
    """All rows of a read-only query, as [{column: text}]."""
    with closing(connection or connect()) as conn:
        cursor = conn.cursor()
        try:
            if params is None:
                cursor.execute(query)
            else:
                cursor.execute(query, params)
            rows = cursor.fetchall()
        except pymssql.Error as exc:
            raise DwhError(f"DWH 查询失败：{_message(exc)}") from None
    return [{column: _text(value) for column, value in row.items()} for row in rows]


def fetch_stores():
    return fetch(STORE_QUERY)


def fetch_calendar_days(first, last):
    """Read the DWH date dimension for an explicit administrative sync."""
    return fetch("""
        SELECT [Date] AS calendar_date, WeekYear, WeekNum
        FROM DW_DM.dbo.D_DIM_Date
        WHERE [Date] >= %s AND [Date] <= %s
    """, params=(first, last))


def server_version(connection):
    cursor = connection.cursor()
    cursor.execute("SELECT @@VERSION AS version")
    return (cursor.fetchone() or {}).get("version", "").splitlines()[0].strip()
