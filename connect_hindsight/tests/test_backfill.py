from datetime import date, timedelta
from unittest.mock import patch

from markupsafe import Markup

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from .common import MemoryCommon


@tagged("post_install", "-at_install")
class TestBackfill(MemoryCommon):
    """Historical correspondence replay: the per-partner form action and the
    all-partners wizard/cron job. Both enqueue directly and are idempotent."""

    def _historical_message(self):
        """Post a customer message while capture is OFF, so only the backfill
        path (not live capture) enqueues it."""
        settings = self.env["connect.settings"].sudo()
        settings.set_param("memory_enabled", False)
        self.customer.message_post(
            body=Markup("<p>Historical email from the customer.</p>"),
            author_id=self.contact.id, message_type="comment",
            subtype_xmlid="mail.mt_comment")
        settings.set_param("memory_enabled", True)

    def _count(self):
        return self.env["connect.hindsight.outbox"].sudo().search_count(
            [("commercial_partner_id", "=", self.customer.id)])

    def test_partner_backfill_enqueues_history_then_idempotent(self):
        self._historical_message()
        self.assertEqual(self._count(), 0)
        self.customer.action_memory_backfill()
        first = self._count()
        self.assertGreater(first, 0, "backfill must queue historical messages")
        self.customer.action_memory_backfill()
        self.assertEqual(self._count(), first,
                         "a second backfill must add nothing (de-dup)")

    def test_memory_event_count_on_partner(self):
        self._historical_message()
        self.customer.action_memory_backfill()
        self.customer.invalidate_recordset(["memory_event_count"])
        self.assertGreater(self.customer.memory_event_count, 0)

    def test_backfill_wizard_creates_and_runs_job(self):
        self._historical_message()
        wizard = self.env["connect.hindsight.backfill.wizard"].create({
            "date_from": date.today() - timedelta(days=3650),
        })
        wizard.action_preview()
        self.assertGreaterEqual(wizard.estimate, 1)
        action = wizard.action_start()
        self.assertEqual(action["res_model"], "connect.hindsight.backfill")
        job = self.env["connect.hindsight.backfill"].browse(action["res_id"])
        self.assertTrue(job.exists())
        self.assertGreaterEqual(job.processed, 1)
        self.assertIn(job.state, ("running", "done"))

    def test_backfill_job_lifecycle(self):
        job = self.env["connect.hindsight.backfill"].create({
            "date_from": date.today() - timedelta(days=30),
        })
        job.action_cancel()
        self.assertEqual(job.state, "cancelled")
        self.assertEqual(job._process_batch(), 0,
                         "a cancelled job must process nothing")
        job.action_resume()
        self.assertEqual(job.state, "running")

    def test_disabled_capture_pauses_history(self):
        self._historical_message()
        self.env['connect.settings'].sudo().set_param('memory_enabled', False)
        job = self.env['connect.hindsight.backfill'].create({'date_from': date.today() - timedelta(days=1)})
        self.assertEqual(job._process_batch(), 0)
        self.assertFalse(job.last_message_id)
        self.assertFalse(self._count())

    def _job(self, **values):
        return self.env["connect.hindsight.backfill"].create({
            "date_from": date.today() - timedelta(days=1), **values})

    def test_unreadable_messages_do_not_end_the_job(self):
        self._historical_message()
        last = self.env["mail.message"].search([], order="id desc", limit=1)
        admin = new_test_user(self.env, login="hs_admin",
                              groups="base.group_user,connect.group_admin")
        job = self._job(batch_size=1, last_message_id=last.id - 1)
        Message = type(self.env["mail.message"])
        original = Message._search

        def hide_all(records, domain, offset=0, limit=None, order=None, **kwargs):
            if not records.env.su:
                return records.browse()._as_query()
            return original(records, domain, offset, limit, order, **kwargs)

        with patch.object(Message, "_search", hide_all):
            self.assertEqual(job.with_user(admin)._process_batch(), 1)
        self.assertEqual(job.state, "running")
        self.assertEqual(self._count(), 1)

    def test_dates_use_the_time_zone_of_the_job_owner(self):
        self._historical_message()
        last = self.env["mail.message"].search([], order="id desc", limit=1)
        last.date = "2024-01-02 03:00:00"  # still January 1 in Los Angeles
        admin = new_test_user(self.env, login="hs_admin_tz", tz="America/Los_Angeles",
                              groups="base.group_user,connect.group_admin")
        job = self.env["connect.hindsight.backfill"].with_user(admin).create({
            "date_from": "2024-01-01", "date_to": "2024-01-01",
            "last_message_id": last.id - 1})
        cron_user = self.env.ref("base.user_root")
        cron_user.tz = "UTC"
        job.with_user(cron_user).with_context(tz=False)._process_batch()
        self.assertEqual(job.processed, 1)

    def test_cron_notices_a_job_cancelled_between_batches(self):
        job = self._job()
        self.env.flush_all()
        batches = []

        def process(record):
            batches.append(record.id)
            record.env.cr.execute(
                "UPDATE connect_hindsight_backfill SET state = 'cancelled' WHERE id = %s",
                [record.id])
            return 1

        with patch.object(type(job), "_process_batch", process), \
                patch.object(self.env.cr, "commit"):
            job._cron_run()
        self.assertEqual(batches.count(job.id), 1)
        self.assertEqual(job.state, "cancelled")

    def test_broken_message_is_skipped(self):
        self._historical_message()
        last = self.env["mail.message"].search([], order="id desc", limit=1)
        job = self._job(last_message_id=last.id - 1)

        def broken(thread, message, target):
            thread.env.cr.execute("SELECT 1 / 0")

        with patch.object(type(self.customer), "_memory_build_envelope", broken), \
                mute_logger("odoo.sql_db", "odoo.addons.connect_hindsight.models.memory_mixin"):
            job._process_batch()
        self.assertEqual(job.skipped, 1)
        self.assertEqual(job.state, "done")

    def test_batch_size_must_be_positive(self):
        for size in (0, -1):
            with self.assertRaises(ValidationError):
                self._job(batch_size=size)

    def test_shared_record_keeps_message_company(self):
        company = self.env["res.company"].create({"name": "Second company"})
        self._historical_message()
        self.customer.message_ids.filtered(
            lambda m: m.author_id == self.contact).record_company_id = company
        self.customer.action_memory_backfill()
        row = self.env["connect.hindsight.outbox"].search(
            [("commercial_partner_id", "=", self.customer.id)])
        self.assertEqual(row.company_id, company)

    def test_partner_backfill_includes_archived_contacts(self):
        self._historical_message()
        self.contact.active = False
        self.customer.action_memory_backfill()
        self.assertEqual(self._count(), 1)

    def test_partner_backfill_skips_unreadable_messages(self):
        self._historical_message()
        Message = type(self.env["mail.message"])
        with patch.object(Message, "_filtered_access", autospec=True,
                          side_effect=lambda messages, operation: messages.browse()):
            self.customer.action_memory_backfill()
        self.assertFalse(self._count())

    def test_partner_backfill_requires_connect_access(self):
        user = new_test_user(self.env, login="hs_plain", groups="base.group_user")
        with self.assertRaises(AccessError):
            self.customer.with_user(user).action_memory_backfill()
