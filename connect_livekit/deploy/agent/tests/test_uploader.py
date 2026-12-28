"""Uploader state + scan tests using a fake Odoo client."""
from unittest.mock import patch

import httpx

from connect_livekit_agent.config import AgentSettings
from connect_livekit_agent.odoo_client import OdooClient
from connect_livekit_agent.uploader import Uploader


class _FakeOdoo:
    def __init__(self):
        self.uploaded = []

    def upload_recording_sync(self, filename, data):
        self.uploaded.append((filename, data))
        return True


def _settings(tmp_path):
    return AgentSettings(
        odoo_url="x", agent_token="y",
        egress_out_dir=str(tmp_path / "out"),
        state_dir=str(tmp_path / "state"),
    )


def test_scan_uploads_and_records_state(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "connect_livekit_agent.uploader.Uploader._is_stable",
        lambda self, path: True)
    out = tmp_path / "out"
    out.mkdir()
    (out / "EG_1.ogg").write_bytes(b"audio")
    (out / "notes.txt").write_bytes(b"ignore me")
    odoo = _FakeOdoo()
    up = Uploader(_settings(tmp_path), odoo)
    up.scan_once()
    assert odoo.uploaded == [("EG_1.ogg", b"audio")]
    # Second scan does not re-upload (state persisted).
    up2 = Uploader(_settings(tmp_path), odoo)
    up2.scan_once()
    assert len(odoo.uploaded) == 1


def test_growing_file_is_retried_after_poll_limit(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    path = out / "EG_1.ogg"
    path.write_bytes(b"start")
    client = _FakeOdoo()
    uploader = Uploader(_settings(tmp_path), client)
    monkeypatch.setattr("connect_livekit_agent.uploader.time.sleep",
                        lambda _: path.write_bytes(path.read_bytes() + b"x"))
    uploader.scan_once()
    assert not client.uploaded and not uploader.uploaded
    monkeypatch.setattr("connect_livekit_agent.uploader.time.sleep", lambda _: None)
    uploader.scan_once()
    assert client.uploaded == [(path.name, path.read_bytes())]


def test_empty_file_does_not_hold_up_the_scan(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    (out / "EG_1.ogg").touch()
    (out / "EG_2.ogg").write_bytes(b"audio")
    client = _FakeOdoo()
    naps = []
    monkeypatch.setattr("connect_livekit_agent.uploader.time.sleep", naps.append)
    Uploader(_settings(tmp_path), client).scan_once()
    assert client.uploaded == [("EG_2.ogg", b"audio")]
    assert len(naps) == 1


def test_redirect_is_not_an_upload_receipt():
    client = OdooClient("https://odoo.example.com", "test-token")
    with patch.object(httpx, "put", return_value=httpx.Response(302)):
        assert not client.upload_recording_sync("EG.ogg", b"audio")
