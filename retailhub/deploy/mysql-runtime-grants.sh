#!/bin/sh
# First boot only: keep the runtime DB account at DML, as required by the audit-log contract.
# The Docker image has created the database and user before processing init scripts.
(
  set -eu
  case "$MYSQL_DATABASE" in
    ''|*[!A-Za-z0-9_]*) echo 'MYSQL_DATABASE must be a simple SQL identifier' >&2; exit 1 ;;
  esac
  case "$MYSQL_USER" in
    ''|*[!A-Za-z0-9_]*) echo 'MYSQL_USER must contain only letters, digits and underscores' >&2; exit 1 ;;
  esac
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --protocol=socket -uroot <<SQL
REVOKE ALL PRIVILEGES, GRANT OPTION FROM '${MYSQL_USER}'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON \`${MYSQL_DATABASE}\`.* TO '${MYSQL_USER}'@'%';
SQL
)
