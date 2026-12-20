"""Static defaults for shared tables when only the core registry is loaded."""

from odoo.tools import SQL


def install_column_defaults(model, names):
    # A module can already be installed in PostgreSQL before its Python
    # extension joins the registry. Only mirror known literal defaults.
    clauses = [
        SQL('ALTER COLUMN %s SET DEFAULT %s', SQL.identifier(name), model._fields[name].default(model))
        for name in names
    ]
    model.env.cr.execute(SQL('ALTER TABLE %s %s', SQL.identifier(model._table), SQL(', ').join(clauses)))
