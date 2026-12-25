from odoo.tests import TransactionCase
from psycopg2 import sql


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
                copy = sql.Identifier('qa_twilio_' + table)
                self.env.cr.execute(sql.SQL('CREATE TEMP TABLE {} (LIKE {} INCLUDING DEFAULTS) ON COMMIT DROP').format(copy, sql.Identifier(table)))
                self.env.cr.execute("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = %s AND column_name <> ALL(%s)
                """, [table, list(names)])
                drop = sql.SQL(', ').join(sql.SQL('DROP COLUMN {}').format(sql.Identifier(c)) for c, in self.env.cr.fetchall())
                self.env.cr.execute(sql.SQL('ALTER TABLE {} {}').format(copy, drop))
                columns = sql.SQL(', ').join(map(sql.Identifier, names))
                self.env.cr.execute(sql.SQL('INSERT INTO {} DEFAULT VALUES RETURNING {}').format(copy, columns))
                self.assertEqual(self.env.cr.fetchone(), tuple(
                    self.env[model]._fields[name].default(self.env[model]) for name in names))
