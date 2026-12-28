from odoo.addons.connect import compat
from psycopg2 import IntegrityError

from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import ConnectCrmTestCommon


@tagged('post_install', '-at_install', 'connect_crm_models')
class TestModels(ConnectCrmTestCommon):

    def test_connect_call_added_fields(self):
        fields = self.Call._fields
        self.assertEqual(fields['lead'].type, 'many2one')
        self.assertEqual(fields['lead'].comodel_name, 'crm.lead')
        self.assertEqual(fields['source'].type, 'many2one')
        self.assertEqual(fields['source'].comodel_name, 'utm.source')
        self.assertEqual(fields['ref'].type, 'reference')

    def test_ref_selection_includes_crm_lead(self):
        sel = dict(self.Call._fields['ref']._description_selection(self.env))
        self.assertIn('crm.lead', sel)

    def test_crm_lead_added_fields(self):
        lf = self.Lead._fields
        self.assertEqual(lf['connect_calls'].type, 'one2many')
        self.assertEqual(lf['connect_calls'].comodel_name, 'connect.call')
        self.assertEqual(lf['connect_calls_count'].type, 'integer')
        self.assertEqual(lf['mobile'].type, 'char')
        self.assertEqual(lf['phone_normalized'].type, 'char')
        self.assertEqual(lf['mobile_normalized'].type, 'char')

    def test_settings_autocreate_fields(self):
        expected = {
            'auto_create_leads_for_in_calls',
            'auto_create_leads_for_in_answered_calls',
            'auto_create_leads_for_in_missed_calls',
            'auto_create_leads_for_in_unknown_callers',
            'auto_create_leads_for_out_calls',
            'auto_create_leads_for_out_answered_calls',
            'auto_create_leads_for_out_missed_calls',
            'auto_create_leads_sales_person',
            'auto_create_leads_type',
        }
        missing = expected - set(self.env['connect.settings']._fields)
        self.assertFalse(missing, 'Missing settings fields: %s' % missing)

    def test_message_configuration_destination_has_lead(self):
        # The extension moved to the auto-installed connect_twilio_crm
        # bridge; the model only exists when connect_twilio is installed.
        if 'connect.twilio.message_configuration' not in self.env:
            self.skipTest('connect_twilio / connect_twilio_crm not installed')
        MC = self.env['connect.twilio.message_configuration']
        sel = dict(MC._fields['destination']._description_selection(self.env))
        self.assertIn('crm.lead', sel)

    def test_utm_source_phone_field_present(self):
        self.assertIn('phone', self.Source._fields)

    def test_utm_source_phone_unique_on_insert(self):
        self.Source.create({'name': 'SrcA', 'phone': '+380440000011'})
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self.Source.create({'name': 'SrcB', 'phone': '+380440000011'})
                self.env['base'].flush()

    def test_utm_source_phone_unique_on_update(self):
        self.Source.create({'name': 'SrcA', 'phone': '+380440000021'})
        other = self.Source.create({'name': 'SrcB', 'phone': '+380440000022'})
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                other.phone = '+380440000021'
                self.env['base'].flush()

    def test_phone_normalized_compute(self):
        lead = self._create_lead(phone='+380671234567', mobile='+14155550123')
        self.env['base'].flush()
        self.assertEqual(lead.phone_normalized, '+380671234567')
        self.assertEqual(lead.mobile_normalized, '+14155550123')

    def test_new_customer_keeps_the_mobile(self):
        lead = self._create_lead(contact_name='New customer', mobile='+14155550124')
        self.assertEqual(lead._prepare_customer_values('New customer')['mobile'], '+14155550124')

    def test_phone_normalized_cleared_when_empty(self):
        lead = self._create_lead(phone='+380671234567')
        lead.phone = False
        compat.invalidate_recordset(lead, ['phone_normalized'])
        self.assertFalse(lead.phone_normalized)

    def test_source_lookup_ignores_number_format(self):
        blank = self.Source.create({'name': 'No phone'})
        source = self.Source.create({'name': 'Formatted', 'phone': '+380 44 000-00-77'})
        self.assertEqual(self.Source._get_source_by_number('+380440000077'), source)
        self.assertEqual(self.Source._get_source_by_number('380440000077'), source)
        self.assertFalse(self.Source._get_source_by_number(False))
        self.assertFalse(blank.copy().phone)
        self.assertFalse(source.copy().phone)
