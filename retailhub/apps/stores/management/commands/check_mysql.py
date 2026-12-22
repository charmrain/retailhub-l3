"""Inspect the connected MySQL instance without printing credentials or changing data."""

from django.core.management.base import BaseCommand, CommandError
from django.db import connection


class Command(BaseCommand):
    help = "Show MySQL server version and connection settings (including Tencent TXSQL)."

    def handle(self, *args, **options):
        if connection.vendor != "mysql":
            raise CommandError("当前连接不是 MySQL，请检查 MYSQL_* 配置。")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT VERSION(), @@version_comment, DATABASE(), "
                "@@character_set_database, @@collation_database, "
                "@@default_storage_engine, @@session.transaction_isolation, @@session.sql_mode"
            )
            values = cursor.fetchone()
        labels = ("version", "version_comment", "database", "charset", "collation", "engine", "isolation", "sql_mode")
        for label, value in zip(labels, values):
            self.stdout.write(f"{label}: {value}")
        if values[3] != "utf8mb4" or values[4] != "utf8mb4_0900_as_cs":
            self.stderr.write(self.style.WARNING(
                "当前库的字符集/排序规则不是 utf8mb4 / utf8mb4_0900_as_cs；请核对现有表与业务标识的大小写、重音比较。"
            ))
        if values[5].lower() != "innodb":
            self.stderr.write(self.style.WARNING("默认存储引擎不是 InnoDB，请由 DBA 核对事务表配置。"))
