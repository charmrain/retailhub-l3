"""MySQL 8.0 connection settings shared by local development and Tencent CDB."""


def mysql_database_config(environ):
    options = {
        "charset": "utf8mb4",
        "isolation_level": "read committed",
        # Preserve the instance's other SQL modes; reject silent data truncation.
        "init_command": "SET SESSION sql_mode = CONCAT_WS(',', NULLIF(@@sql_mode, ''), 'STRICT_TRANS_TABLES')",
    }
    if environ.get("MYSQL_SSL_CA"):
        options["ssl"] = {"ca": environ["MYSQL_SSL_CA"], "check_hostname": True}
    return {
        "ENGINE": "django.db.backends.mysql",
        "NAME": environ.get("MYSQL_DATABASE", "retailhub"),
        "USER": environ.get("MYSQL_USER", "retailhub"),
        "PASSWORD": environ.get("MYSQL_PASSWORD", ""),
        "HOST": environ.get("MYSQL_HOST", "db"),
        "PORT": environ.get("MYSQL_PORT", "3306"),
        "CONN_MAX_AGE": 60,
        "OPTIONS": options,
        # Keep case/accent-sensitive identifiers consistent with the previous PostgreSQL database.
        "TEST": {"CHARSET": "utf8mb4", "COLLATION": "utf8mb4_0900_as_cs"},
    }
