"""Generate real compressed inputs without fixture files or an external CLI."""
import base64
import hashlib
import io
import json
from types import SimpleNamespace
import wave

import pytest

from connect_asterisk_agent import audio as decoder, pbx
from connect_asterisk_agent.audio import audio, InvalidAudio


def compressed(container, codec):
    import av

    source = io.BytesIO()
    with av.open(source, mode='w', format=container) as writer:
        stream = writer.add_stream(codec, rate=44100)
        stream.codec_context.layout = 'mono'
        frame = av.AudioFrame(format='s16', layout='mono', samples=4410)
        frame.sample_rate = 44100
        frame.planes[0].update(b'\x11\x32' * frame.samples)
        for packet in stream.encode(frame) + stream.encode(None):
            writer.mux(packet)
    return source.getvalue()


@pytest.mark.parametrize('container,codec', [('mp3', 'mp3'), ('ogg', 'flac'), ('mp4', 'aac'), ('adts', 'aac')])
def test_decode_to_pbx_pcm(container, codec):
    result = audio(base64.b64encode(compressed(container, codec)))
    with wave.open(io.BytesIO(result)) as reader:
        assert reader.getparams()[:3] == (1, 2, 8000)
        assert 700 <= reader.getnframes() <= 1500
        assert any(reader.readframes(reader.getnframes()))
    assert audio(base64.b64encode(result)) == result
    with pytest.raises(InvalidAudio):
        audio(base64.b64encode(result[:-100]))


def test_decoder_limits_before_emitting_any_audio(monkeypatch):
    import resource

    raw = compressed('mp4', 'aac')
    limits = {}
    monkeypatch.setattr(resource, 'setrlimit', limits.__setitem__)
    source, target = io.BytesIO(raw), io.BytesIO()
    monkeypatch.setattr(decoder, 'sys', SimpleNamespace(
        platform='linux', stdin=SimpleNamespace(buffer=source), stdout=SimpleNamespace(buffer=target)))
    with pytest.raises(InvalidAudio):
        decoder.convert('mp3')
    assert limits[resource.RLIMIT_CPU] == (12, 12)
    assert limits[resource.RLIMIT_CORE] == (0, 0)
    assert limits[resource.RLIMIT_AS] == (512 * 1024 ** 2,) * 2
    source.seek(0)
    monkeypatch.setattr(decoder, 'MAX_SAMPLES', 100)
    with pytest.raises(InvalidAudio):
        decoder.convert('mov')
    assert not target.getvalue()
    source.seek(0)
    monkeypatch.setattr(decoder, 'MAX_SAMPLES', 1600)
    decoder.convert('mov')
    target.seek(0)
    with wave.open(target) as reader:
        assert reader.getparams()[:3] == (1, 2, 8000)
        assert 700 <= reader.getnframes() <= 1500


@pytest.mark.parametrize('content', [b'ID3' + bytes(400), b'OggS' + bytes(80), b'#EXTM3U\n' + bytes(50)])
def test_bad_sound_preserves_active_revision(tmp_path, monkeypatch, content):
    monkeypatch.setattr(pbx, 'HOME', tmp_path)
    monkeypatch.setattr(pbx, 'cli', lambda op: '0 active channels' if op == 'calls' else 'Asterisk 24.0')
    (tmp_path / 'initial').mkdir()
    pbx.switch('stable', tmp_path / 'initial')
    pbx.switch('current', tmp_path / 'initial')
    payload = json.dumps(dict(protocol=1, revision=2, destinations=[],
                              media={'1': base64.b64encode(content).decode()}))
    publisher = pbx.Publisher()
    with pytest.raises(InvalidAudio):
        publisher.apply(payload, hashlib.sha256(payload.encode()).hexdigest())
    assert publisher.revision == 0
    assert (tmp_path / 'current').resolve() == tmp_path / 'initial'
    assert not list(tmp_path.glob('revision-*'))
