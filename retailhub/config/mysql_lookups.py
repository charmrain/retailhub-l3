"""Keep Django's explicit i-lookups case-insensitive on MySQL case-sensitive columns.

Identifiers stay case-sensitive for exact/unique comparisons. Only iexact,
icontains, istartswith and iendswith lower both operands, including admin searches.
"""

from django.db.models import CharField, TextField
from django.db.models.lookups import IContains, IEndsWith, IExact, IStartsWith


class _MySQLCaseInsensitive:
    def as_mysql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        rhs = self.get_rhs_op(connection, f"LOWER({rhs})")
        return f"LOWER({lhs}) {rhs}", [*lhs_params, *rhs_params]


class MySQLIExact(_MySQLCaseInsensitive, IExact):
    pass


class MySQLIContains(_MySQLCaseInsensitive, IContains):
    pass


class MySQLIStartsWith(_MySQLCaseInsensitive, IStartsWith):
    pass


class MySQLIEndsWith(_MySQLCaseInsensitive, IEndsWith):
    pass


def register_mysql_lookups():
    for field in (CharField, TextField):
        for lookup in (MySQLIExact, MySQLIContains, MySQLIStartsWith, MySQLIEndsWith):
            field.register_lookup(lookup)
