from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user


class TestReceptionListing(TransactionCase):
    def test_inactive_product_and_service_drafts(self):
        product = self.env['product.product'].create({
            'name': 'Valve', 'list_price': 22.50, 'description_sale': 'Replacement valve',
            'default_code': 'INTERNAL', 'standard_price': 13.00,
        })
        service = self.env['product.template'].create({'name': 'Installation', 'type': 'service'})
        with patch.object(type(self.env['connect.settings']), '_elevenlabs_api') as api:
            draft = product.sudo().action_elevenlabs_reception()['params']
            appointment = service.sudo().action_elevenlabs_reception()['params']
            api.assert_not_called()
        self.assertEqual(draft['operation'], 'smb_create_product')
        self.assertEqual(draft['body'], {'name': 'Valve', 'description': 'Replacement valve', 'price': 22.5,
                                         'pricing_mode': 'fixed', 'orderable': False, 'is_active': False})
        self.assertEqual(appointment['operation'], 'smb_create_service')
        self.assertEqual(appointment['body'], {'name': 'Installation', 'pricing_mode': 'quote', 'is_active': False})

    def test_reject_other_companies_unlisted_products_and_operators(self):
        product = self.env['product.product'].create({'name': 'Spare'})
        operator = new_test_user(self.env, login='el_stock_user', groups='connect.group_user')
        with self.assertRaises(AccessError):
            product.with_user(operator).action_elevenlabs_reception()
        company = self.env['res.company'].create({'name': 'Separate seller'})
        other = self.env['product.product'].sudo().create({'name': 'Other spare', 'company_id': company.id})
        with self.assertRaises(AccessError):
            other.with_company(self.env.company).action_elevenlabs_reception()
        product.sale_ok = False
        with self.assertRaises(ValidationError):
            product.sudo().action_elevenlabs_reception()
