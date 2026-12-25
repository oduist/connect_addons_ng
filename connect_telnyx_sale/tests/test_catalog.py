from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import SalesCase


@tagged('post_install', '-at_install')
class TestTelnyxCatalog(SalesCase):

    def test_exact_public_price_from_odoo_on_every_request(self):
        answer = self.lookup('  ch-42  ')
        self.assertEqual(answer, {
            'ok': True, 'language': 'en_US', 'product': 'Oak chair', 'price': 88.75,
            'unit': self.product.uom_id.name, 'currency': self.product.currency_id.name,
        })
        self.product.list_price = 94.53
        self.assertEqual(self.lookup()['price'], 94.53)
        self.product.list_price = 0
        self.assertFalse(self.lookup()['ok'])

    def test_number_reassignment_uses_default_catalog_language(self):
        for code in ('fr_FR', 'de_DE'):
            self.env['res.lang']._activate_lang(code)
        self.assistant.language_mode = 'contact'
        original = self.env['res.partner'].create({
            'name': 'Original caller', 'phone': self.leg.caller, 'lang': 'fr_FR'})
        self.call.partner = original
        self.assertEqual(self.lookup()['language'], 'fr_FR')
        original.phone = False
        default = self.lookup()
        self.assertEqual(default['language'], 'en_US')
        replacement = self.env['res.partner'].create({
            'name': 'New number owner', 'phone': self.leg.caller, 'lang': 'de_DE'})
        self.assertEqual(self.assistant._strict_partner_match(self.leg.caller, self.env.company), (replacement, 1))
        self.assertEqual(self.lookup(), default)
        self.assertEqual(self.call.partner, original)

    def test_public_variant_price_includes_attribute_extra(self):
        attribute = self.env['product.attribute'].create({'name': 'Cover'})
        values = self.env['product.attribute.value'].create([
            {'attribute_id': attribute.id, 'name': name} for name in ('Walnut', 'Natural')])
        template = self.env['product.template'].create({
            'name': 'Cabinet', 'list_price': 150,
            'attribute_line_ids': [(0, 0, {'attribute_id': attribute.id, 'value_ids': [(6, 0, values.ids)]})],
        })
        variant, other = template.product_variant_ids
        variant.default_code, other.default_code = 'SIDE-10', 'SIDE-11'
        variant.product_template_attribute_value_ids.price_extra = 7.5
        self.assistant.catalog_product_ids = variant
        self.assertEqual(self.lookup('side-10')['price'], 157.5)
        self.assertFalse(self.lookup('SIDE-11')['ok'])

    def test_no_catalog_listing_or_overrides(self):
        for payload in ({}, None, {'reference': ['CH-42']}, {'reference': '*'}, {'reference': 'CH%'},
                        {'reference': 'CH-42', 'lang': 'de_DE'}, {'reference': 'CH-42', 'company_id': 1},
                        {'reference': 'CH-42', 'price': 1}, {'reference': 'CH-42', 'qty': 8},
                        {'reference': 'CH-42\nall'}, {'reference': 'СH-42'}, {'reference': 'CH-43'}):
            self.assertEqual(self.assistant._execute_tool('lookup_catalog_product', payload, self.leg.sid),
                             {'ok': False, 'error': 'product_unavailable'})

    def test_public_tool_and_data_require_opt_in(self):
        def tools():
            return [item['webhook'] for item in self.assistant._tool_payload()
                    if item.get('webhook', {}).get('name') == 'lookup_catalog_product']
        self.assertEqual(tools()[0]['body_parameters']['required'], ['reference'])
        self.assertIn('lookup_catalog_product', self.assistant._effective_instructions())
        self.assistant.catalog_enabled = False
        self.assertFalse(tools())
        self.assertFalse(self.lookup()['ok'])
        self.assertNotIn('lookup_catalog_product', self.assistant._effective_instructions())

    def test_current_variant_eligibility_and_collisions(self):
        second = self.env['product.product'].create({'name': 'Pine chair', 'default_code': 'PINE'})
        self.assistant.catalog_product_ids |= second
        second.default_code = 'ch-42'
        self.assertFalse(self.lookup()['ok'])
        with self.assertRaises(ValidationError):
            self.assistant._check_sales_catalog()
        second.default_code = 'PINE'
        self.product.sale_ok = False
        self.assertFalse(self.lookup()['ok'])
        self.product.sale_ok = True
        self.product.active = False
        self.assertFalse(self.lookup()['ok'])

    def test_untrusted_or_changed_leg_cannot_access_even_public_prices(self):
        self.assertTrue(self.lookup()['ok'])
        for record, attr, value in (
                (self.leg, 'telnyx_capture_verified', False), (self.leg, 'technical_direction', 'outbound-api'),
                (self.leg, 'parent_sid', 'other'), (self.leg, 'status', 'completed'),
                (self.call, 'caller', '+12025550101'), (self.call, 'telnyx_logged', False),
                (self.call, 'direction', 'outgoing'), (self.call, 'routing_company_id', False),
                (self.call, 'telnyx_ai_assistant', False), (self.call, 'answered_user', self.env.user.id),
                (self.call, 'caller_user', self.env.user.id),
                (self.call, 'status', 'completed'), (self.assistant, 'active', False),
                (self.settings, 'telnyx_verify_requests', False)):
            with self.subTest(field=attr):
                previous = record[attr]
                record[attr] = value
                self.assertFalse(self.lookup()['ok'])
                record[attr] = previous
        self.binding.return_value = 'moved'
        self.assertFalse(self.lookup()['ok'])

    def test_other_company_product_and_call_are_rejected(self):
        company = self.env['res.company'].create({'name': 'Other sales company'})
        self.call.routing_company_id = company
        self.assertFalse(self.lookup()['ok'])
        product = self.env['product.product'].with_company(company).create({
            'name': 'Other product', 'default_code': 'Q-1', 'company_id': company.id,
        })
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.assistant.catalog_product_ids = product

    def test_only_admins_configure_prices(self):
        user = new_test_user(self.env, login='telnyx-catalog-reader', groups='base.group_user,connect.group_user')
        with self.assertRaises(AccessError):
            self.assistant.with_user(user).read(['catalog_product_ids'])
        with self.assertRaises(AccessError):
            self.assistant.with_user(user).write({'catalog_enabled': False})
