from unittest.mock import patch

from .common import ConnectSaleTestCommon


class TestProcessEvent(ConnectSaleTestCommon):

    def test_incoming_call_links_open_order(self):
        """Drive the real connect.call.process_call_event() hook end-to-end
        (first-leg channel -> call creation) and assert the Sale bridge's
        order-by-partner auto-link runs as a side effect, rather than faking
        the link by hand."""
        order = self.Order.create({'partner_id': self.partner.id})
        self.env['base'].flush()
        # Set the channel's partner directly: connect core's number-matching
        # (_find_partner) is exercised by the core module's own tests, not
        # here — we only need call.partner populated so the Sale bridge's
        # order-by-partner lookup has something to act on.
        channel = self._create_channel(
            'sale-pce1', caller=self.partner.phone, called='+380670000001',
            partner=self.partner.id,
        )
        channel.status = 'completed'
        with self.mock_connect_reload_view(), \
                patch.object(type(self.Call), 'register_call_post_message') as post:
            call_id = self.Call.process_call_event(channel)
        self.assertTrue(call_id)
        self.assertEqual(channel.call.partner, self.partner)
        self.assertEqual(channel.call.sale_order, order)
        self.assertIn(order, [args[0] for args, _ in post.call_args_list])

    def test_get_ref_reflects_sale_order(self):
        order = self.Order.create({'partner_id': self.partner.id})
        call = self._create_call()
        call.sale_order = order
        self.assertEqual(call.ref, order)

    def test_create_from_order_button_backlinks_call(self):
        call = self._create_call()
        order = self.Order.with_context(connect_sale_order_call_id=call.id).create({
            'partner_id': self.partner.id,
        })
        self.env['base'].flush()
        self.assertEqual(call.sale_order, order)
