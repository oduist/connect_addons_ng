from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.addons.connect.compat import check_access


class ResPartner(models.Model):
    _inherit = "res.partner"

    memory_backfill_cursor = fields.Integer(copy=False, groups="connect.group_admin")
    memory_event_count = fields.Integer(
        string="Memory events", compute="_compute_memory_event_count")

    def _compute_memory_event_count(self):
        outbox = self.env["connect.hindsight.outbox"].sudo()
        for partner in self:
            commercial = partner.commercial_partner_id or partner
            partner.memory_event_count = outbox.search_count(
                [("commercial_partner_id", "=", commercial.id)]) \
                if commercial.id else 0

    def action_memory_events(self):
        self.ensure_one()
        commercial = self.commercial_partner_id or self
        return {
            "type": "ir.actions.act_window",
            "name": _("Memory events"),
            "res_model": "connect.hindsight.outbox",
            "view_mode": "tree,form",
            "domain": [("commercial_partner_id", "=", commercial.id)],
            "context": {"create": False},
        }

    def action_memory_backfill(self):
        """Enqueue this customer's existing correspondence into connect.hindsight.outbox:
        mail.message on ANY document where the company (or its contacts) is the
        external author or a recipient. Synchronous, idempotent (dedup_key per
        message+bank). No cron — meant for a per-partner backfill from the form."""
        self.ensure_one()
        # The method is callable over RPC, where the button's group is ignored.
        check_access(self.env["connect.hindsight.outbox"], "read")
        commercial = self.commercial_partner_id or self
        # Contacts who left the customer are archived, their messages still count.
        family = self.env["res.partner"].with_context(active_test=False).search(
            [("commercial_partner_id", "=", commercial.id)])
        mixin = self.env["connect.hindsight.mixin"]
        if not mixin._memory_enabled():
            raise UserError(_("Enable memory capture before running backfill."))
        limit = 5000
        # Sudo: mail.message drops unreadable rows after applying the limit,
        # which would look like the end of the history. Page over all rows and
        # then keep the ones this user may read.
        candidates = self.env["mail.message"].sudo().search(
            [("id", ">", commercial.sudo().memory_backfill_cursor),
             ("message_type", "in", ("email", "comment")),
             ("model", "!=", False),
             ("model", "not in", ("mail.channel", "discuss.channel")),
             "|", "|", ("author_id", "in", family.ids),
             ("notification_ids.res_partner_id", "in", family.ids),
             ("partner_ids", "in", family.ids)],
            order="id", limit=limit)
        messages = self.env["mail.message"].search(
            [("id", "in", candidates.ids)], order="id")
        outbox = self.env["connect.hindsight.outbox"]
        # already in the queue (or already shipped) -> not re-created (enqueue is
        # idempotent on dedup_key+content_hash); count them separately so a second
        # click reports "0 new" instead of misleading "all queued".
        existing = set(outbox.sudo().search([
            ("commercial_partner_id", "=", commercial.id),
            ("state", "in", ("pending", "sent")),
        ]).mapped(lambda r: (r.dedup_key, r.content_hash)))
        new = already = 0
        skipped = len(candidates) - len(messages)
        for message in messages:
            matched = False
            for envelope in mixin._memory_history_envelopes(message):
                if envelope["scope"]["commercial_partner_id"] != commercial.id:
                    continue
                matched = True
                key = (envelope["dedup_key"], envelope["content_hash"])
                if key in existing:
                    already += 1
                else:
                    outbox._enqueue(envelope)
                    existing.add(key)
                    new += 1
            if not matched:
                skipped += 1
        note = _("%(n)s new queued, %(a)s already in memory, %(s)s skipped.") % {
            "n": new, "a": already, "s": skipped}
        commercial.sudo().memory_backfill_cursor = candidates[-1].id if len(candidates) == limit else 0
        if len(candidates) == limit:
            note += _(" (limited to %s per run)") % limit
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"title": _("Memory backfill"), "message": note,
                       "type": "success", "sticky": False},
        }

    def action_memory_summary(self):
        """Queue a 'reflect' request about this customer. The external memory
        service answers asynchronously into connect.hindsight.inbox."""
        self.ensure_one()
        commercial = self.commercial_partner_id or self
        engine = self.env["connect.settings"].sudo().get_param(
            "memory_default_engine") or False
        inbox = self.env["connect.hindsight.inbox"]._submit(
            query=_("Give a concise summary of what we know about %s.")
            % commercial.display_name,
            query_type="reflect",
            scope={
                "commercial_partner_id": commercial.id,
                "commercial_partner_name": commercial.display_name,
            },
            res_model="res.partner",
            res_id=self.id,
            engine=engine,
        )
        return {
            "type": "ir.actions.act_window",
            "res_model": "connect.hindsight.inbox",
            "res_id": inbox.id,
            "view_mode": "form",
            "target": "new",
        }
