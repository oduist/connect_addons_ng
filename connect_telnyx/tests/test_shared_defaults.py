from types import SimpleNamespace

from odoo.tests import TransactionCase, tagged
from psycopg2 import sql
from odoo.tools.safe_eval import safe_eval


@tagged('at_install', '-post_install')
class TestTelnyxSharedDefaults(TransactionCase):

    def test_shared_fields_are_distinct_in_export_and_configuration(self):
        for model, names in (
            ('connect.user', ['telnyx_busy_exten', 'telnyx_no_answer_exten', 'telnyx_unreachable_exten']),
            ('connect.call', ['telnyx_photo_status', 'telnyx_service_photos']),
            ('res.partner', ['telnyx_phone_advice', 'telnyx_mobile_advice']),
        ):
            with self.subTest(model=model):
                definitions = self.env[model].with_context(lang='en_US').fields_get(names, ['string'])
                self.assertEqual(len({definitions[name]['string'] for name in names}), len(names))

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
            table = sql.Identifier('qa_defaults_' + model._table)
            selected = sql.SQL(', ').join(sql.Identifier(column) for column in columns)
            self.env.cr.execute(sql.SQL('CREATE TEMP TABLE {} (LIKE {} INCLUDING DEFAULTS) ON COMMIT DROP').format(table, sql.Identifier(model._table)))
            self.env.cr.execute("""
                SELECT column_name FROM information_schema.columns
                 WHERE table_schema = current_schema() AND table_name = %s AND column_name <> ALL(%s)
            """, [model._table, columns])
            # Drop core columns, including the original id sequence default.
            drop = sql.SQL(', ').join(sql.SQL('DROP COLUMN {}').format(sql.Identifier(c)) for c, in self.env.cr.fetchall())
            self.env.cr.execute(sql.SQL('ALTER TABLE {} {}').format(table, drop))
            self.env.cr.execute(sql.SQL('INSERT INTO {} DEFAULT VALUES RETURNING {}').format(table, selected))
            self.assertEqual(self.env.cr.fetchone(), tuple(model._fields[key].default(model) for key in columns))

    def test_partial_registry_blocks_private_and_identified_receipts(self):
        messages = self.env['connect.message'].sudo().create([
            dict({'from_number': '+12025550173', 'to_number': '+12025550174'}, **vals)
            for vals in ({}, {'message_type': 'mms'}, {'message_type': 'WhatsApp'},
                         {'message_type': 'RCS'}, {'message_sid': 'carrier-id'},
                         {'message_type': 'sms', 'num_media': 1})
        ])
        self.assertEqual(messages[0].message_type, 'sms')
        user = SimpleNamespace(env={'connect.message': {'message_type', 'message_sid', 'num_media'}})
        for suffix in ('service_messages', 'whatsapp_receipts', 'operator_receipts'):
            rule = self.env.ref('connect_telnyx.rule_telnyx_' + suffix)
            domain = safe_eval(rule.domain_force, {'user': user})
            self.assertEqual(messages.filtered_domain(domain), messages[:1], suffix)
