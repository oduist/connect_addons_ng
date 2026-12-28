"""Plugin cascade wiring tests (constructors only, no network)."""
from unittest.mock import patch

from connect_livekit_agent.config import AgentSettings
from connect_livekit_agent import session_factory


def _settings():
    return AgentSettings(odoo_url="x", agent_token="y")


def test_build_stt_openai_without_language():
    # An empty agent language means automatic detection. The plugin default
    # is English and openai.STT(language=None) crashes inside LanguageCode().
    config = {"stt_provider": "openai", "language": "",
              "keys": {"openai": "sk-test"}}
    with patch("livekit.plugins.openai.STT") as stt:
        session_factory.build_stt(config, _settings())
    assert stt.call_args.kwargs["detect_language"] is True
    assert "language" not in stt.call_args.kwargs
    assert session_factory.build_stt(config, _settings()) is not None


def test_build_stt_openai_with_language():
    config = {"stt_provider": "openai", "language": "de",
              "keys": {"openai": "sk-test"}}
    assert session_factory.build_stt(config, _settings()) is not None


def test_build_stt_deepgram_without_language():
    config = {"stt_provider": "deepgram", "language": "",
              "keys": {"deepgram": "dg-test"}}
    assert session_factory.build_stt(config, _settings()) is not None


def test_prefilled_openai_names_do_not_reach_other_vendors():
    config = {"stt_provider": "deepgram", "stt_model": "whisper-1",
              "tts_provider": "elevenlabs", "tts_model": "tts-1",
              "voice": "alloy"}
    with patch("livekit.plugins.deepgram.STT") as stt, \
            patch("livekit.plugins.elevenlabs.TTS") as tts:
        session_factory.build_stt(config, _settings())
        session_factory.build_tts(config, _settings())
        assert stt.call_args.kwargs["model"] == "nova-3"
        assert set(tts.call_args.kwargs) == {"api_key"}
        config.update(stt_model="nova-2", tts_model="eleven_v3", voice="abc")
        session_factory.build_stt(config, _settings())
        session_factory.build_tts(config, _settings())
    assert stt.call_args.kwargs["model"] == "nova-2"
    assert tts.call_args.kwargs["model"] == "eleven_v3"
    assert tts.call_args.kwargs["voice_id"] == "abc"
