import json
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from requests import Response
from requests.exceptions import ConnectionError as EngineDown, HTTPError

from odoo.tests import BaseCase, HttpCase, tagged

from ..deploy import hindsight_gateway as gateway


@tagged("post_install", "-at_install")
class TestHindsightEndpoints(HttpCase):
    """The token-protected JSON-RPC contract used by the external memory
    service to pull events, ack them, claim requests and write answers back."""

    TOKEN = "test-token-123"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        settings = cls.env["connect.settings"].sudo()
        settings.set_param("memory_enabled", True)
        settings.set_param("memory_service_token", cls.TOKEN)
        cls.customer = cls.env["res.partner"].create({
            "name": "Umbrella Corp", "is_company": True})

    def _call(self, path, params, token_header=None):
        headers = {"Content-Type": "application/json"}
        if token_header:
            headers["X-Memory-Token"] = token_header
        body = json.dumps({"jsonrpc": "2.0", "method": "call", "params": params})
        response = self.url_open(path, data=body.encode(), headers=headers)
        response.raise_for_status()
        return response.json().get("result")

    # ------------------------------------------------------------------
    # auth
    # ------------------------------------------------------------------
    def test_outbox_fetch_requires_token(self):
        self.assertEqual(
            self._call("/connect_hindsight/outbox/fetch", {"limit": 5}),
            {"error": "unauthorized"})

    def test_outbox_fetch_rejects_wrong_token(self):
        self.assertEqual(
            self._call("/connect_hindsight/outbox/fetch", {"limit": 5},
                       token_header="nope"),
            {"error": "unauthorized"})

    # ------------------------------------------------------------------
    # outbox pull + ack round-trip
    # ------------------------------------------------------------------
    def test_outbox_fetch_and_ack_roundtrip(self):
        row = self.env["connect.hindsight.outbox"].sudo()._enqueue({
            "event_id": "evt-http-1", "dedup_key": "http-1",
            "content_hash": "sha256:h", "domain": "partner", "kind": "message",
            "scope": {"commercial_partner_id": self.customer.id}, "text": "hi",
        })
        result = self._call("/connect_hindsight/outbox/fetch", {"limit": 100},
                            token_header=self.TOKEN)
        self.assertIn(row.id, [e["id"] for e in result["events"]])
        acked = self._call("/connect_hindsight/outbox/ack",
                           {"token": self.TOKEN, "ids": [row.id], "ok": True})
        self.assertEqual(acked, {"acked": 1})
        self.env.invalidate_all()
        self.assertEqual(row.state, "sent")

    # ------------------------------------------------------------------
    # inbox claim + answer round-trip
    # ------------------------------------------------------------------
    def test_inbox_answer_requires_id(self):
        self.assertEqual(
            self._call("/connect_hindsight/inbox/answer",
                       {"token": self.TOKEN, "answer": "x"}),
            {"error": "missing id"})

    def test_inbox_claim_and_answer_roundtrip(self):
        request = self.env["connect.hindsight.inbox"].sudo()._submit(query="ship status?")
        claimed = self._call("/connect_hindsight/inbox/fetch",
                             {"token": self.TOKEN, "limit": 50})
        self.assertIn(request.id, [r["id"] for r in claimed["requests"]])
        self.env.invalidate_all()
        self.assertEqual(request.state, "processing")
        stored = self._call("/connect_hindsight/inbox/answer",
                            {"token": self.TOKEN, "id": request.id,
                             "answer": {"text": "ships tomorrow"}})
        self.assertEqual(stored, {"stored": True})
        self.env.invalidate_all()
        self.assertEqual(request.state, "done")
        self.assertEqual(request.answer_text, "ships tomorrow")

    def test_gateway_cycle(self):
        """Use the production gateway against Odoo, replacing only the engine."""
        scope = {"commercial_partner_id": self.customer.id}
        row = self.env["connect.hindsight.outbox"].sudo()._enqueue({
            "domain": "partner", "kind": "message", "scope": scope, "text": "hi",
        })
        question = self.env["connect.hindsight.inbox"].sudo()._submit(
            query="ship status?", scope=scope)
        cfg = SimpleNamespace(odoo_base=self.base_url(), odoo_token=self.TOKEN,
                              bank_prefix="partner-", batch=100)
        # HttpCase's session connects each HTTP request to the test transaction.
        with patch.object(gateway, "requests", self.opener), \
                patch.object(gateway, "hs_retain") as retain, \
                patch.object(gateway, "hs_reflect", return_value={"text": "tomorrow"}) as reflect:
            gateway.process_outbox(cfg)
            gateway.process_inbox(cfg)
        self.env.invalidate_all()
        bank = f"partner-{self.customer.id}"
        retain.assert_any_call(cfg, bank, json.loads(row.payload))
        reflect.assert_any_call(cfg, bank, "ship status?", tags=None)
        self.assertEqual(row.state, "sent")
        self.assertEqual(question.state, "done")
        self.assertEqual(question.answer_text, "tomorrow")


@tagged("post_install", "-at_install")
class TestHindsightGateway(BaseCase):
    """Gateway failure handling, with Odoo and the engine replaced."""

    def setUp(self):
        super().setUp()
        self.cfg = SimpleNamespace(odoo_token="t", bank_prefix="partner-", batch=10)
        self.calls = []

    def _http_error(self, status):
        response = Response()
        response.status_code = status
        return HTTPError(str(status), response=response)

    def _outbox(self, *effects):
        events = [{"id": number, "payload": {"scope": {"commercial_partner_id": 7}}}
                  for number in range(1, len(effects) + 1)]

        def odoo_call(cfg, path, params):
            self.calls.append((path, params))
            return {"events": events} if path == "outbox/fetch" else {}

        with patch.object(gateway, "odoo_call", odoo_call), \
                patch.object(gateway, "hs_retain", side_effect=effects):
            result = gateway.process_outbox(self.cfg)
        return result, [(p["ids"], p["ok"]) for path, p in self.calls if path == "outbox/ack"]

    def test_unavailable_engine_leaves_events_pending(self):
        for error in (EngineDown("down"), *map(self._http_error, (401, 402, 429, 503))):
            self.calls = []
            result, acks = self._outbox({}, error, {})
            self.assertEqual(result, (1, 0))
            self.assertEqual(acks, [([1], True)])

    def test_refused_event_fails_alone(self):
        for status in (400, 500, 504):
            self.calls = []
            result, acks = self._outbox(self._http_error(status), {})
            self.assertEqual(result, (1, 1))
            self.assertEqual(acks, [([1], False), ([2], True)])

    def test_finished_events_are_acknowledged_before_an_interruption(self):
        with self.assertRaises(KeyboardInterrupt):
            self._outbox({}, KeyboardInterrupt())
        acks = [params["ids"] for path, params in self.calls if path == "outbox/ack"]
        self.assertEqual(acks, [[1]])

    def test_dotenv_ignores_inline_comments(self):
        lines = ('HS_URL=http://localhost:8069   # the Odoo URL\n'
                 'HS_TOKEN="a #b"  # quoted\nHS_HASH=a#b\nHS_EMPTY=  # nothing\n')
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ):
            with open(os.path.join(folder, ".env"), "w") as env_file:
                env_file.write(lines)
            with patch.object(gateway, "__file__", os.path.join(folder, "gateway.py")):
                gateway.load_dotenv()
            values = [os.environ[key] for key in ("HS_URL", "HS_TOKEN", "HS_HASH", "HS_EMPTY")]
        self.assertEqual(values, ["http://localhost:8069", "a #b", "a#b", ""])

    def test_undelivered_answer_does_not_stop_other_requests(self):
        answers = []

        def odoo_call(cfg, path, params):
            if path == "inbox/fetch":
                return {"requests": [
                    {"id": number, "request": {"scope": {"commercial_partner_id": 7}}}
                    for number in (1, 2)]}
            answers.append((params["id"], params["ok"]))
            if params["id"] == 1:
                raise EngineDown("Odoo is restarting")
            return {}

        with patch.object(gateway, "odoo_call", odoo_call), \
                patch.object(gateway, "hs_reflect", return_value={"text": "yes"}):
            self.assertEqual(gateway.process_inbox(self.cfg), 1)
        self.assertEqual(answers, [(1, True), (2, True)])
