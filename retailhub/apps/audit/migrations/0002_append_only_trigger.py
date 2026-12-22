"""Make audit_auditlog append-only at the database level (system design 13.1).

UPDATE is rejected. PostgreSQL also guards TRUNCATE; MySQL requires the runtime
account to have no DROP privilege (TRUNCATE does not fire MySQL triggers).
DELETE is allowed only for records
older than the 12-month retention period, which is what purge_audit_log removes.
Changing the retention period means a new migration that replaces this function.
"""

from django.db import migrations

CREATE_SQL = """
CREATE OR REPLACE FUNCTION audit_auditlog_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'audit_auditlog is append-only: UPDATE is not allowed';
    ELSIF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'audit_auditlog is append-only: TRUNCATE is not allowed';
    ELSIF TG_OP = 'DELETE' THEN
        IF OLD.occurred_at >= now() - interval '12 months' THEN
            RAISE EXCEPTION 'audit_auditlog: only records older than 12 months can be deleted';
        END IF;
        RETURN OLD;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER audit_auditlog_guard_rows
    BEFORE UPDATE OR DELETE ON audit_auditlog
    FOR EACH ROW EXECUTE FUNCTION audit_auditlog_guard();

CREATE TRIGGER audit_auditlog_guard_truncate
    BEFORE TRUNCATE ON audit_auditlog
    FOR EACH STATEMENT EXECUTE FUNCTION audit_auditlog_guard();
"""

DROP_SQL = """
DROP TRIGGER IF EXISTS audit_auditlog_guard_truncate ON audit_auditlog;
DROP TRIGGER IF EXISTS audit_auditlog_guard_rows ON audit_auditlog;
DROP FUNCTION IF EXISTS audit_auditlog_guard();
"""



MYSQL_CREATE_SQL = [
    """CREATE TRIGGER audit_auditlog_guard_update
       BEFORE UPDATE ON audit_auditlog FOR EACH ROW
       SIGNAL SQLSTATE '45000'
       SET MESSAGE_TEXT = 'audit_auditlog is append-only: UPDATE is not allowed'""",
    """CREATE TRIGGER audit_auditlog_guard_delete
       BEFORE DELETE ON audit_auditlog FOR EACH ROW
       BEGIN
           IF OLD.occurred_at >= UTC_TIMESTAMP(6) - INTERVAL 12 MONTH THEN
               SIGNAL SQLSTATE '45000'
               SET MESSAGE_TEXT = 'audit_auditlog: only records older than 12 months can be deleted';
           END IF;
       END""",
]


def create_guards(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "mysql":
        for sql in MYSQL_CREATE_SQL:
            schema_editor.execute(sql)
    elif vendor == "postgresql":
        # Preserve the old migration path; already-applied PostgreSQL migrations stay valid.
        schema_editor.execute(CREATE_SQL)
    else:
        raise RuntimeError(f"Audit database triggers are not implemented for {vendor}")


def drop_guards(apps, schema_editor):
    if schema_editor.connection.vendor == "mysql":
        schema_editor.execute("DROP TRIGGER IF EXISTS audit_auditlog_guard_update")
        schema_editor.execute("DROP TRIGGER IF EXISTS audit_auditlog_guard_delete")
    else:
        schema_editor.execute(DROP_SQL)


class Migration(migrations.Migration):

    dependencies = [
        ("audit", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(create_guards, reverse_code=drop_guards, atomic=False),
    ]
