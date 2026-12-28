import logging

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)

# correspondence candidate domain (same gate as live capture, minus the
# external-participant test which is applied per message via _memory_targets)
BASE_DOMAIN = [
    ("message_type", "in", ("email", "comment")),
    ("model", "!=", False),
    ("model", "not in", ("mail.channel", "discuss.channel")),
]


class MemoryBackfill(models.Model):
    """Background job that enqueues historical correspondence of ALL partners
    (mail.message on any document, from `date_from`) into connect.hindsight.outbox, in
    batches driven by ir.cron. Idempotent (dedup_key + tombstones), resumable
    via a message-id cursor."""

    _name = "connect.hindsight.backfill"
    _description = "Memory Backfill Job"
    _order = "id desc"

    date_from = fields.Date(required=True)
    date_to = fields.Date()
    batch_size = fields.Integer(default=500, required=True)
    last_message_id = fields.Integer(
        default=0, help="Cursor: last processed mail.message id.")
    state = fields.Selection(
        [("running", "Running"), ("done", "Done"), ("cancelled", "Cancelled")],
        default="running", required=True, index=True)
    estimate = fields.Integer(help="Candidate messages at creation time.")
    processed = fields.Integer()
    enqueued = fields.Integer(help="Events sent to the outbox (incl. deduped).")
    skipped = fields.Integer(help="Messages without external correspondence.")

    @api.constrains("batch_size")
    def _check_batch_size(self):
        # Zero reads every message at once and a negative LIMIT is an SQL error.
        if any(record.batch_size <= 0 for record in self):
            raise ValidationError(_("The batch size must be greater than zero."))

    def _message_domain(self):
        self.ensure_one()
        domain = list(BASE_DOMAIN) + [("date", ">=", self.date_from)]
        if self.date_to:
            domain.append(("date", "<=", self.date_to))
        return domain

    def _process_batch(self):
        self.ensure_one()
        mixin = self.env["connect.hindsight.mixin"]
        if self.state != "running" or not mixin._memory_enabled():
            return 0
        # Sudo: jobs are admin-only and cover all partners. Without it
        # mail.message drops unreadable rows after applying the limit, and a
        # short batch would end the job early.
        # Dates mean days of the user who started the job. The cron user has
        # another time zone and would cut the last day short.
        messages = self.env["mail.message"].sudo().with_context(
            tz=self.sudo().create_uid.tz).search(
            self._message_domain() + [("id", ">", self.last_message_id)],
            order="id asc", limit=self.batch_size)
        if not messages:
            self.state = "done"
            return 0
        outbox = self.env["connect.hindsight.outbox"]
        enq = skip = 0
        for message in messages:
            envelopes = mixin._memory_history_envelopes(message)
            for envelope in envelopes:
                outbox._enqueue(envelope)
            enq += len(envelopes)
            if not envelopes:
                skip += 1
        self.write({
            "last_message_id": messages[-1].id,
            "processed": self.processed + len(messages),
            "enqueued": self.enqueued + enq,
            "skipped": self.skipped + skip,
            "state": "done" if len(messages) < self.batch_size else "running",
        })
        return len(messages)

    @api.model
    def _cron_run(self, batches_per_job=10):
        for job in self.search([("state", "=", "running")], order="id"):
            for _i in range(batches_per_job):
                if job.state != "running" or not job._process_batch():
                    break
                self.env.cr.commit()  # persist progress, keep batches resumable
                # Odoo 20 keeps the cache on commit. Notice a cancelled job.
                self.env.invalidate_all()

    def action_run_now(self):
        self.ensure_one()
        self._process_batch()
        return True

    def action_cancel(self):
        self.write({"state": "cancelled"})

    def action_resume(self):
        self.write({"state": "running"})


class MemoryBackfillWizard(models.TransientModel):
    _name = "connect.hindsight.backfill.wizard"
    _description = "Backfill all partners"

    date_from = fields.Date(
        required=True, string="From date",
        default=lambda self: fields.Date.context_today(self)
        - relativedelta(months=6))
    date_to = fields.Date(string="To date (optional)")
    batch_size = fields.Integer(default=500, required=True)
    estimate = fields.Integer(string="Candidate messages", readonly=True)

    @api.constrains("batch_size")
    def _check_batch_size(self):
        # Zero reads every message at once and a negative LIMIT is an SQL error.
        if any(record.batch_size <= 0 for record in self):
            raise ValidationError(_("The batch size must be greater than zero."))

    def _message_domain(self):
        domain = list(BASE_DOMAIN) + [("date", ">=", self.date_from)]
        if self.date_to:
            domain.append(("date", "<=", self.date_to))
        return domain

    def action_preview(self):
        self.ensure_one()
        # Sudo: count the same messages the job will process.
        self.estimate = self.env["mail.message"].sudo().search_count(
            self._message_domain())
        return {
            "type": "ir.actions.act_window",
            "res_model": "connect.hindsight.backfill.wizard",
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_start(self):
        self.ensure_one()
        job = self.env["connect.hindsight.backfill"].create({
            "date_from": self.date_from,
            "date_to": self.date_to,
            "batch_size": self.batch_size,
            "estimate": self.env["mail.message"].sudo().search_count(
                self._message_domain()),
            "state": "running",
        })
        job._process_batch()   # first batch now for instant feedback; cron drains the rest
        return {
            "type": "ir.actions.act_window",
            "name": _("Backfill job"),
            "res_model": "connect.hindsight.backfill",
            "res_id": job.id,
            "view_mode": "form",
            "target": "current",
        }
