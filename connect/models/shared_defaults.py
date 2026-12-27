"""Static defaults for shared tables while the registry is still loading."""

from psycopg2 import sql


def install_column_defaults(model, names):
    # A module can already be installed in PostgreSQL before its Python
    # extension joins the registry. Only mirror known literal defaults.
    clauses = [
        sql.SQL('ALTER COLUMN {} SET DEFAULT %s').format(sql.Identifier(name))
        for name in names
    ]
    model.env.cr.execute(
        sql.SQL('ALTER TABLE {} {}').format(sql.Identifier(model._table), sql.SQL(', ').join(clauses)),
        [model._fields[name].default(model) for name in names],
    )
