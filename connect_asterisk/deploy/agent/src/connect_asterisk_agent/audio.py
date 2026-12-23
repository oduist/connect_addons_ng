"""Decode only approved in-memory audio, outside the AMI process."""
import base64
import io
from pathlib import Path
import subprocess
import sys
import wave

MAX_BYTES = 10 * 1024 * 1024
MAX_SAMPLES = 600 * 8000


class InvalidAudio(ValueError):
    """The PBX could not prepare a published sound."""


def compressed_format(data):
    if data.startswith(b'OggS'):
        return 'ogg'
    if data[4:8] == b'ftyp':
        return 'mov'
    if len(data) >= 2 and data[0] == 255 and data[1] & 0xF6 == 0xF0:
        return 'aac'
    if data.startswith(b'ID3') or (len(data) >= 2 and data[0] == 255 and data[1] & 0xE6 == 0xE2):
        return 'mp3'
    raise InvalidAudio('Unsupported format')


def audio(encoded):
    try:
        raw = base64.b64decode(encoded, validate=True)
        if not 44 < len(raw) <= MAX_BYTES:
            raise InvalidAudio('Invalid audio size')
        if not raw.startswith(b'RIFF'):
            kind = compressed_format(raw)
            raw = subprocess.run(
                [sys.executable, '-I', str(Path(__file__).resolve()), kind],
                input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env={'LC_ALL': 'C'}, timeout=20, check=True).stdout
        with wave.open(io.BytesIO(raw)) as stream:
            frames = stream.getnframes()
            if (stream.getparams()[:3] != (1, 2, 8000) or not frames or frames > MAX_BYTES // 2
                    or len(stream.readframes(frames)) != 2 * frames):
                raise InvalidAudio('Expected 8 kHz mono PCM16')
        return raw
    except (ValueError, wave.Error, EOFError, OSError, subprocess.SubprocessError) as exc:
        raise InvalidAudio('Audio conversion failed') from exc


def convert(kind):
    import resource

    if sys.platform == 'linux':
        limit = 512 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    import av

    source = sys.stdin.buffer.read(MAX_BYTES + 1)
    if len(source) > MAX_BYTES or kind != compressed_format(source):
        raise InvalidAudio()
    target = io.BytesIO()
    options = {'protocol_whitelist': 'none', 'max_streams': '8'}
    if kind == 'mov':
        options.update(enable_drefs='0', use_absolute_path='0')
    with av.open(io.BytesIO(source), format=kind, options=options) as media, wave.open(target, 'wb') as out:
        if len(media.streams.audio) != 1:
            raise InvalidAudio()
        stream = media.streams.audio[0]
        if stream.codec_context.name not in ('mp3', 'mp3float', 'aac', 'vorbis', 'opus', 'flac', 'alac'):
            raise InvalidAudio()
        stream.codec_context.thread_count = 1
        out.setparams((1, 2, 8000, 0, 'NONE', ''))
        resample = av.AudioResampler(format='s16', layout='mono', rate=8000)

        def emit(frames):
            for chunk in frames:
                if out.tell() + chunk.samples > MAX_SAMPLES:
                    raise InvalidAudio()
                out.writeframesraw(bytes(chunk.planes[0])[:chunk.samples * 2])

        for frame in media.decode(stream):
            emit(resample.resample(frame))
        emit(resample.resample(None))
        if not out.tell():
            raise InvalidAudio()
    sys.stdout.buffer.write(target.getvalue())


if __name__ == '__main__':
    convert(sys.argv[1])
