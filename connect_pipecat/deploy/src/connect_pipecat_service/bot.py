import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import WebSocket

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    ControlFrame,
    EndFrame,
    Frame,
    FunctionCallResultProperties,
    LLMRunFrame,
    OutputAudioRawFrame,
    TTSSpeakFrame,
    UninterruptibleFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.anthropic.llm import AnthropicLLMService
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.services.deepgram.tts import DeepgramTTSService
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.openai.stt import OpenAISTTService
from pipecat.services.openai.tts import OpenAITTSService
from pipecat.transcriptions.language import Language
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.workers.runner import WorkerRunner

from .odoo_client import OdooClient
from .serializer import AudioForkFrameSerializer

logger = logging.getLogger(__name__)

# A speech service that fails must not keep the caller from a human.
SPEECH_TIMEOUT = 30.0
DEEPGRAM_RETRY_DELAY = 1.0
# mod_audio_fork plays audio in blocks of up to 240 ms and keeps the rest until
# more arrives. Without trailing silence the end of a reply waits for the next.
TRAILING_SILENCE = {'push_silence_after_stop': True, 'silence_time_s': 0.4}


@dataclass
class SpeechPlayedFrame(ControlFrame, UninterruptibleFrame):
    """Reaches the end of the pipeline after all speech queued before it.

    A caller who interrupts drops that speech, and the frame arrives at once.
    """

    played: asyncio.Event = field(default_factory=asyncio.Event)


class SpeechPlayedNotifier(FrameProcessor):
    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, SpeechPlayedFrame):
            frame.played.set()
        else:
            await self.push_frame(frame, direction)


@dataclass
class CallState:
    call_uuid: str
    agent_id: int
    odoo: OdooClient
    transferred: bool = False
    hangup_sent: bool = False
    # A transfer that still waits for its announcement to be played.
    transfer_requested: bool = False

    control: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def transfer(self):
        # Stopping the named fork can close the media socket *before* Odoo
        # responds. Serialize terminal callbacks with the in-flight transfer.
        async with self.control:
            return await self._transfer()

    async def _transfer(self):
        # The end of the session can already have carried out this request.
        if not self.transfer_requested or self.hangup_sent or self.transferred:
            return self.transferred
        self.transfer_requested = False
        result = await self.odoo.transfer(self.call_uuid, self.agent_id)
        self.transferred = result.get('ok') is True
        return self.transferred

    async def hangup_unless_transferred(self):
        async with self.control:
            if self.transfer_requested:
                # The session ended first, for example because the agent also
                # called end_call. The caller still has to reach the human.
                try:
                    await self._transfer()
                except RuntimeError:
                    logger.exception('Could not confirm transfer for %s', self.call_uuid)
            if self.transferred or self.hangup_sent:
                return self.hangup_sent
            try:
                result = await self.odoo.hangup(self.call_uuid)
                self.hangup_sent = result.get('ok') is True
            except Exception:
                logger.exception('Could not hang up %s', self.call_uuid)
            return self.hangup_sent


def _language(code: str) -> Language:
    try:
        return Language(code)
    except ValueError:
        return Language.EN


# Regional codes that Deepgram publishes for both Nova-2 and Nova-3. The other
# agent languages have only a base code in at least one of them.
DEEPGRAM_REGIONAL = (
    'da-DK', 'en-GB', 'en-US', 'nl-BE', 'pt-BR', 'pt-PT', 'sv-SE', 'zh-CN',
)


def _deepgram_language(code: str) -> Language:
    return _language(code if code in DEEPGRAM_REGIONAL else code.split('-')[0])


def _pace_reconnects(stt: DeepgramSTTService):
    """Wait after a failed connection before the next attempt.

    Pipecat retries in a tight loop. A rejected key or a network failure would
    flood Deepgram and the log, and slow down the other calls of this process.
    """
    listen = stt._client.listen.v1
    connect = listen.connect
    failed = False

    @asynccontextmanager
    async def paced_connect(**kwargs):
        nonlocal failed
        if failed:
            await asyncio.sleep(DEEPGRAM_RETRY_DELAY)
        failed = True
        async with connect(**kwargs) as connection:
            failed = False
            yield connection

    listen.connect = paced_connect
    return stt


def _build_stt(config: dict[str, Any]):
    item = config['stt']
    language = _language(config['language'])
    if item['provider'] == 'openai':
        return OpenAISTTService(
            api_key=item['api_key'],
            settings=OpenAISTTService.Settings(
                model=item['model'], language=language,
            ),
        )
    if item['provider'] == 'deepgram':
        return _pace_reconnects(DeepgramSTTService(
            api_key=item['api_key'], sample_rate=16000,
            settings=DeepgramSTTService.Settings(
                model=item['model'], language=_deepgram_language(config['language']),
                smart_format=False, endpointing=300,
                utterance_end_ms=1000,
            ),
        ))
    raise ValueError('Unsupported STT provider: {}'.format(item['provider']))


def _build_llm(config: dict[str, Any]):
    item = config['llm']
    instruction = config['system_prompt']
    if config.get('transfer', {}).get('enabled'):
        instruction += '\n\n' + config['transfer'].get('prompt', '')
        instruction += '\nUse transfer_to_human when a transfer is appropriate.'
    instruction += '\nUse end_call when the conversation is explicitly finished.'
    if item['provider'] == 'openai':
        return OpenAILLMService(
            api_key=item['api_key'],
            settings=OpenAILLMService.Settings(
                model=item['model'], system_instruction=instruction,
            ),
        )
    if item['provider'] == 'anthropic':
        return AnthropicLLMService(
            api_key=item['api_key'],
            settings=AnthropicLLMService.Settings(
                model=item['model'], system_instruction=instruction,
                # Pipecat runs only the last of several tools in one reply. A
                # transfer followed by end_call would hang up on the caller.
                extra={'tool_choice': {
                    'type': 'auto', 'disable_parallel_tool_use': True,
                }},
            ),
        )
    raise ValueError('Unsupported LLM provider: {}'.format(item['provider']))


def _build_tts(config: dict[str, Any]):
    item = config['tts']
    language = _language(config['language'])
    if item['provider'] == 'openai':
        # OpenAI always returns 24 kHz PCM. Without an explicit rate Pipecat
        # labels it with the 16 kHz pipeline rate and it plays slowly.
        return OpenAITTSService(
            api_key=item['api_key'], sample_rate=24000, **TRAILING_SILENCE,
            settings=OpenAITTSService.Settings(
                model=item['model'], voice=item['voice'], language=language,
            ),
        )
    if item['provider'] == 'elevenlabs':
        return ElevenLabsTTSService(
            api_key=item['api_key'], sample_rate=16000, **TRAILING_SILENCE,
            settings=ElevenLabsTTSService.Settings(
                model=item['model'], voice=item['voice'], language=language,
            ),
        )
    if item['provider'] == 'deepgram':
        return DeepgramTTSService(
            api_key=item['api_key'], sample_rate=16000, **TRAILING_SILENCE,
            settings=DeepgramTTSService.Settings(
                model=item['model'], voice=item['voice'], language=language,
            ),
        )
    raise ValueError('Unsupported TTS provider: {}'.format(item['provider']))


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ' '.join(
            str(part.get('text', '')) for part in content
            if isinstance(part, dict) and part.get('type') == 'text'
        ).strip()
    return ''


def _transcript(messages: list[Any]) -> str:
    lines = []
    labels = {'user': 'Caller', 'assistant': 'Agent'}
    for message in messages:
        if not isinstance(message, dict) or message.get('role') not in labels:
            continue
        text = _content_text(message.get('content')).strip()
        if text:
            lines.append('{}: {}'.format(labels[message['role']], text))
    return '\n'.join(lines)


async def _summarize(config: dict[str, Any], transcript: str) -> str:
    if not transcript:
        return ''
    prompt = 'Summarize this phone call concisely. Include outcomes and next steps.\n\n' + transcript
    item = config['llm']
    async with httpx.AsyncClient(timeout=30.0) as client:
        if item['provider'] == 'openai':
            response = await client.post(
                'https://api.openai.com/v1/chat/completions',
                headers={'Authorization': 'Bearer {}'.format(item['api_key'])},
                json={
                    'model': item['model'],
                    'messages': [{'role': 'user', 'content': prompt}],
                },
            )
            response.raise_for_status()
            return response.json()['choices'][0]['message']['content'].strip()
        response = await client.post(
            'https://api.anthropic.com/v1/messages',
            headers={
                'x-api-key': item['api_key'],
                'anthropic-version': '2023-06-01',
            },
            json={
                # Newer models think by default, and that counts as output.
                'model': item['model'], 'max_tokens': 4096,
                'messages': [{'role': 'user', 'content': prompt}],
            },
        )
        response.raise_for_status()
        return ''.join(
            part.get('text', '') for part in response.json().get('content', [])
            if part.get('type') == 'text'
        ).strip()


async def run_call(
    websocket: WebSocket,
    call_uuid: str,
    agent_id: int,
    odoo: OdooClient,
):
    state = CallState(call_uuid=call_uuid, agent_id=agent_id, odoo=odoo)
    try:
        await _run_session(websocket, state)
    finally:
        # Provider construction can fail before the serializer is attached.
        if not state.hangup_sent and not state.transferred:
            await state.hangup_unless_transferred()


async def _run_session(websocket: WebSocket, state: CallState):
    odoo, call_uuid, agent_id = state.odoo, state.call_uuid, state.agent_id
    config = await odoo.get_agent(agent_id)
    for service_name in ('stt', 'llm', 'tts'):
        if not config[service_name].get('api_key'):
            raise RuntimeError('{} provider API key is not configured'.format(service_name))

    serializer = AudioForkFrameSerializer(on_disconnect=state.hangup_unless_transferred)
    transport = FastAPIWebsocketTransport(
        websocket,
        FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=16000,
            audio_out_sample_rate=24000,
            audio_out_channels=1,
            audio_out_end_silence_secs=1,
            serializer=serializer,
            session_timeout=config.get('max_duration') or 1800,
            fixed_audio_packet_size=640,
            allowed_origins=[],
        ),
    )
    stt = _build_stt(config)
    llm = _build_llm(config)
    tts = _build_tts(config)

    async def announce_and_transfer():
        # The transfer stops the audio at once. Without this wait it would cut
        # off the sentence that announces it. The silence pushes the last word
        # out of the resampling and packet buffers.
        speech = SpeechPlayedFrame()
        await worker.queue_frames([
            OutputAudioRawFrame(bytes(2 * 16000 * 3 // 10), 16000, 1), speech,
        ])
        try:
            await asyncio.wait_for(speech.played.wait(), SPEECH_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning('Speech did not finish before the transfer of %s', call_uuid)
        return await state.transfer()

    async def transfer_to_human(params: FunctionCallParams, reason: str = ''):
        """Transfer the current caller to a human agent.

        Args:
            reason: Short reason why the caller needs a human.
        """
        if not config.get('transfer', {}).get('enabled'):
            await params.result_callback({'ok': False, 'error': 'transfer_not_configured'})
            return
        state.transfer_requested = True
        try:
            transferred = await asyncio.shield(announce_and_transfer())
        except RuntimeError:
            logger.exception('Could not confirm transfer for %s', call_uuid)
            transferred = False
        if not transferred:
            await params.result_callback({'ok': False, 'error': 'transfer_failed'})
            return
        # The caller has left the agent, so another reply would only add words
        # to the transcript that nobody heard.
        await params.result_callback(
            {'ok': True, 'reason': reason},
            properties=FunctionCallResultProperties(run_llm=False))
        await params.pipeline_worker.queue_frames([EndFrame()])

    async def end_call(params: FunctionCallParams):
        """End the call after the caller and agent have finished talking."""
        await params.result_callback(
            {'ok': True}, properties=FunctionCallResultProperties(run_llm=False))
        # The end frame follows queued speech, and the serializer hangs up when
        # it arrives. Hanging up here would cut off the agent's last words.
        await params.pipeline_worker.queue_frames([EndFrame()])

    tools = [end_call]
    if config.get('transfer', {}).get('enabled'):
        tools.append(transfer_to_human)
    context = LLMContext(tools=tools)
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()),
    )
    pipeline = Pipeline([
        transport.input(), stt, user_aggregator, llm, tts,
        transport.output(), SpeechPlayedNotifier(), assistant_aggregator,
    ])
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=16000,
            audio_out_sample_rate=16000,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
        idle_timeout_secs=config.get('max_duration') or 1800,
    )

    @transport.event_handler('on_client_connected')
    async def on_client_connected(_transport, _client):
        greeting = (config.get('greeting') or '').strip()
        if greeting:
            # Pipecat adds the spoken text to the context itself.
            await worker.queue_frames([TTSSpeakFrame(greeting)])
        else:
            context.add_message({
                'role': 'developer',
                'content': 'Greet the caller briefly and ask how you can help.',
            })
            await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler('on_client_disconnected')
    async def on_client_disconnected(_transport, _client):
        await worker.cancel(reason='FreeSWITCH media WebSocket disconnected')

    @transport.event_handler('on_session_timeout')
    async def on_session_timeout(_transport, _client):
        await worker.queue_frames([EndFrame()])

    runner = WorkerRunner(handle_sigint=False)
    try:
        await runner.add_workers(worker)
        await runner.run()
    finally:
        await state.hangup_unless_transferred()
        transcript = _transcript(context.messages)
        try:
            summary = await _summarize(config, transcript)
        except Exception:
            logger.exception('Could not summarize call %s', call_uuid)
            summary = ''
        try:
            await odoo.post_call_result(call_uuid, transcript, summary)
        except Exception:
            logger.exception('Could not persist call result for %s', call_uuid)
