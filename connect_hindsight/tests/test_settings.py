from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestHindsightSettings(TransactionCase):

    def test_settings_action_opens_hindsight_form(self):
        action = self.env["connect.settings"].open_memory_form()
        view = self.env.ref("connect_hindsight.connect_hindsight_settings_form")
        self.assertEqual(action["view_id"], view.id)
        self.assertEqual(action["res_model"], view.model)

    def test_backfill_action_opens_hindsight_wizard(self):
        action = self.env["connect.settings"].action_open_memory_backfill()
        self.assertEqual(action["res_model"], "connect.hindsight.backfill.wizard")
