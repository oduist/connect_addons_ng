from odoo import fields, models


class ConnectSettings(models.Model):
    _inherit = "connect.settings"

    memory_enabled = fields.Boolean(
        string="Enable memory capture",
        help="When on, customer correspondence is captured into "
             "connect.hindsight.outbox.")
    memory_service_url = fields.Char(string="Memory service URL")
    memory_service_token = fields.Char(string="Memory service token", groups="connect.group_admin")
    memory_default_engine = fields.Char(
        string="Default engine", default="hindsight")
    memory_outbox_retention_days = fields.Integer(
        string="Outbox retention (days)", default=7,
        help="Daily cron vacuums the payload of sent outbox rows older than "
             "this, keeping a thin de-dup tombstone. 0 = keep payloads.")

    def open_memory_form(self):
        rec = self.search([])
        if not rec:
            rec = self.sudo().with_context(no_constrains=True).create({})
        else:
            rec = rec[0]
        return {
            "type": "ir.actions.act_window",
            "res_model": "connect.settings",
            "res_id": rec.id,
            "name": "Hindsight",
            "view_mode": "form",
            "view_id": self.env.ref(
                "connect_hindsight.connect_hindsight_settings_form").id,
            "target": "current",
        }

    def action_open_memory_backfill(self):
        return {
            "type": "ir.actions.act_window",
            "name": "Backfill all partners",
            "res_model": "connect.hindsight.backfill.wizard",
            "view_mode": "form",
            "target": "new",
        }
