from odoo.tests import TransactionCase
from odoo.tools import SQL


class TestTwilioSharedDefaults(TransactionCase):

    def test_partial_registry_can_omit_provider_fields(self):
        for model, names in (
            ('connect.user', ('sip_priority', 'client_priority', 'sip_ring_timeout',
                              'client_ring_timeout', 'twilio_edge')),
            ('connect.settings', ('twilio_region', 'twilio_edge', 'aws_region')),
        ):
            table = self.env[model]._table
            with self.subTest(model=model):
                self.env.cr.execute("""
                    SELECT column_name, is_nullable, column_default
                    FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = %s AND column_name = ANY(%s)
                """, [table, list(names)])
                defaults = {name: expr for name, nullable, expr in self.env.cr.fetchall()
                            if nullable == 'NO' and expr}
                self.assertEqual(set(defaults), set(names))
                # Exercise the actual defaults without relying on type-specific
                # casts in the PostgreSQL representation of column_default.
                copy = SQL.identifier('qa_twilio_' + table)
                self.env.cr.execute(SQL('CREATE TEMP TABLE %s (LIKE %s INCLUDING DEFAULTS) ON COMMIT DROP',
                                        copy, SQL.identifier(table)))
                self.env.cr.execute("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = %s AND column_name <> ALL(%s)
                """, [table, list(names)])
                drop = SQL(', ').join(SQL('DROP COLUMN %s', SQL.identifier(c)) for c, in self.env.cr.fetchall())
                self.env.cr.execute(SQL('ALTER TABLE %s %s', copy, drop))
                columns = SQL(', ').join(map(SQL.identifier, names))
                self.env.cr.execute(SQL('INSERT INTO %s DEFAULT VALUES RETURNING %s', copy, columns))
                self.assertEqual(self.env.cr.fetchone(), tuple(
                    self.env[model]._fields[name].default(self.env[model]) for name in names))
