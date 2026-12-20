from odoo.tests import TransactionCase, tagged
from odoo.tools import SQL


@tagged('at_install', '-post_install')
class TestTelnyxSharedDefaults(TransactionCase):

    def test_required_provider_columns_work_before_the_provider_loads(self):
        # A temporary table exercises PostgreSQL's actual default expressions
        # without creating a second settings singleton or bypassing user ACLs.
        for name in ('connect.user', 'connect.settings'):
            model = self.env[name]
            columns = sorted(
                field.name for field in model._fields.values()
                if field.name.startswith('telnyx_') and field.required and field.store and field.column_type
            )
            self.assertTrue(columns)
            table = SQL.identifier('qa_defaults_' + model._table)
            selected = SQL(', ').join(SQL.identifier(column) for column in columns)
            self.env.cr.execute(SQL('CREATE TEMP TABLE %s (LIKE %s INCLUDING DEFAULTS) ON COMMIT DROP',
                                    table, SQL.identifier(model._table)))
            self.env.cr.execute("""
                SELECT column_name FROM information_schema.columns
                 WHERE table_schema = current_schema() AND table_name = %s AND column_name <> ALL(%s)
            """, [model._table, columns])
            # Drop core columns, including the original id sequence default.
            drop = SQL(', ').join(SQL('DROP COLUMN %s', SQL.identifier(c)) for c, in self.env.cr.fetchall())
            self.env.cr.execute(SQL('ALTER TABLE %s %s', table, drop))
            self.env.cr.execute(SQL('INSERT INTO %s DEFAULT VALUES RETURNING %s', table, selected))
            self.assertEqual(self.env.cr.fetchone(), tuple(model._fields[key].default(model) for key in columns))
