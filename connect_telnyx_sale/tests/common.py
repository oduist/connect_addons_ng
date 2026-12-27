from unittest.mock import patch

from odoo.tests import TransactionCase
from odoo.tests.common import new_test_user
from odoo.addons.connect_telnyx.tests.common import PatcherCase


class SalesCase(PatcherCase, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo().search([], limit=1)
        cls.settings.write({'telnyx_verify_requests': True, 'telnyx_auto_sync': False})
        cls.product = cls.env['product.product'].create({
            'name': 'Oak chair', 'default_code': 'CH-42', 'list_price': 88.75, 'standard_price': 23,
        })
        cls.assistant = cls.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Sales assistant', 'instructions': 'Confirm the reference.', 'sid': 'assistant-sales-test',
            'default_lang': cls.env.ref('base.lang_en').id, 'language_mode': 'fixed', 'transfer_enabled': False,
            'catalog_enabled': True, 'sales_company_id': cls.env.company.id,
            'catalog_product_ids': [(6, 0, cls.product.ids)],
        })
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550144', 'called': '+12025550145', 'direction': 'incoming',
            'status': 'in-progress', 'routing_company_id': cls.env.company.id,
            'telnyx_ai_assistant': cls.assistant.id, 'telnyx_logged': True,
        })
        cls.leg = cls.env['connect.channel'].sudo().create({
            'sid': 'v3:telnyx-sales-test', 'call': cls.call.id, 'technical_direction': 'inbound',
            'caller': cls.call.caller, 'called': cls.call.called,
            'status': 'in-progress', 'telnyx_capture_verified': True,
        })

    def setUp(self):
        super().setUp()
        self.binding = self.startPatcher(patch.object(type(self.settings), '_telnyx_binding_state', return_value='ready'))
        self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request', side_effect=AssertionError))

    def lookup(self, code='CH-42'):
        return self.assistant._execute_tool('lookup_catalog_product', {'reference': code}, self.leg.sid)


class OrderCase(SalesCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.assistant.order_status_enabled = True
        cls.portal = new_test_user(cls.env, login='tnx-order-customer', password='synthetic-order-client',
                                   groups='base.group_portal', email=False)
        cls.partner = cls.portal.partner_id
        cls.partner.write({'phone': '+447700900847', 'country_id': cls.env.ref('base.uk').id})
        cls.call.write({'partner': cls.partner.id, 'caller': cls.partner.phone})
        cls.leg.caller = cls.partner.phone
        cls.order = cls.env['sale.order'].with_context(tracking_disable=True).create({
            'partner_id': cls.partner.id,
            'order_line': [(0, 0, {'product_id': cls.product.id, 'product_uom_qty': 3})],
        })
        cls.order.state = 'sale'
        # tracking_disable avoids mail in tests but also skips the customer
        # subscription required by the Odoo 18 portal's order record rule.
        cls.order.message_subscribe(partner_ids=cls.partner.ids)
        cls.own = cls.order.with_user(cls.portal)

    def check(self):
        return self.assistant._execute_tool('check_order_status', {}, self.leg.sid)

    def approve(self):
        code = self.check()['pairing_code']
        return self.own._voice_decide('approve', code, self.own._voice_panel()['binding'])
