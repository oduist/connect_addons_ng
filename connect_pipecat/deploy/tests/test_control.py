"""Offline call-control and CDR recovery tests for the Pipecat worker."""
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import uvicorn
from deepgram.listen.v1.client import AsyncV1Client
from loguru import logger as pipecat_logger
from pipecat.frames.frames import (
    FunctionCallFromLLM,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.filters.identity_filter import IdentityFilter
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.services.llm_service import LLMService
from pipecat.services.settings import LLMSettings, TTSSettings
from pipecat.services.tts_service import TTSService
from starlette.testclient import TestClient
from starlette.websockets import WebSocketState

from connect_pipecat_service import bot
from connect_pipecat_service.app import build_app
from connect_pipecat_service.bot import CallState, run_call
from connect_pipecat_service.config import ServiceSettings
from connect_pipecat_service.odoo_client import OdooClient


@pytest.mark.asyncio
async def test_disconnect_waits_for_transfer_reply():
    odoo = AsyncMock()
    state = CallState('leg', 1, odoo, transfer_requested=True)
    stopped = asyncio.Event()
    transferred = asyncio.Event()

    async def transfer(*args):
        stopped.set()
        await transferred.wait()
        return {'ok': True}

    odoo.transfer.side_effect = transfer
    task = asyncio.create_task(state.transfer())
    await stopped.wait()
    disconnect = asyncio.create_task(state.hangup_unless_transferred())
    await asyncio.sleep(0)
    transferred.set()
    assert await task
    await disconnect
    odoo.hangup.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejected_commands_do_not_mark_call_ended():
    odoo = AsyncMock()
    state = CallState('leg', 1, odoo, transfer_requested=True)
    odoo.transfer.return_value = {'ok': False}
    assert not await state.transfer()
    odoo.hangup.side_effect = [{'ok': False}, {'ok': True}]
    assert not await state.hangup_unless_transferred()
    assert not state.hangup_sent
    assert await state.hangup_unless_transferred()
    assert state.hangup_sent


@pytest.mark.asyncio
async def test_startup_error_releases_parked_caller():
    odoo = AsyncMock()
    odoo.get_agent.side_effect = RuntimeError('missing configuration')
    odoo.hangup.return_value = {'ok': True}
    with pytest.raises(RuntimeError, match='missing configuration'):
        await run_call(None, 'leg', 1, odoo)
    odoo.hangup.assert_awaited_once_with('leg')


@pytest.mark.asyncio
async def test_delayed_cdr_and_no_transfer_replay():
    client = OdooClient('https://pbx.invalid', 'test')
    request = httpx.Request('POST', 'https://pbx.invalid')
    missing = httpx.Response(404, request=request)
    ok = httpx.Response(200, request=request, json={'ok': True})
    try:
        with patch.object(client._client, 'request', new_callable=AsyncMock) as send, \
                patch('asyncio.sleep', new_callable=AsyncMock) as sleep:
            send.side_effect = [missing] * 8 + [ok]
            assert await client.post_call_result('leg', 'Hello', '') == {'ok': True}
            assert sleep.await_count == 8
            assert max(call.args[0] for call in sleep.await_args_list) == 30
            send.reset_mock()
            send.side_effect = [httpx.ReadTimeout('unknown outcome'), ok]
            with pytest.raises(RuntimeError):
                await client.transfer('leg', 1)
            assert send.await_count == 1
            # Odoo itself waits up to 60 seconds for each FreeSWITCH command.
            assert send.await_args.kwargs['timeout'] > 180
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_call_result_survives_an_odoo_restart():
    client = OdooClient('https://pbx.invalid', 'test')
    ok = httpx.Response(200, request=httpx.Request('POST', 'https://pbx.invalid'), json={'ok': True})
    try:
        with patch.object(client._client, 'request', new_callable=AsyncMock) as send, \
                patch('asyncio.sleep', new_callable=AsyncMock) as sleep:
            # Ten minutes without Odoo. The transcript has no other copy.
            send.side_effect = [httpx.ConnectError('refused')] * 25 + [ok]
            assert await client.post_call_result('leg', 'Hello', '') == {'ok': True}
            assert sum(call.args[0] for call in sleep.await_args_list) > 580
    finally:
        await client.close()


class FakeWebSocket:
    """An open media connection that closes when the test says so."""

    client_state = application_state = WebSocketState.CONNECTED
    headers = {}

    def __init__(self):
        self.closed = asyncio.Event()
        self.audio_bytes = 0

    async def receive(self):
        await self.closed.wait()
        return {'type': 'websocket.disconnect'}

    async def send_bytes(self, data):
        self.audio_bytes += len(data)

    async def send_text(self, data):
        pass

    async def close(self, *args, **kwargs):
        self.closed.set()


class FakeTTS(TTSService):
    async def run_tts(self, text, context_id):
        # One second of speech.
        yield TTSAudioRawFrame(b'\1' * 32000, self.sample_rate, 1, context_id=context_id)


@pytest.mark.asyncio
async def test_greeting_is_transcribed_once():
    odoo = AsyncMock()
    odoo.hangup.return_value = {'ok': True}
    odoo.get_agent.return_value = {
        'greeting': 'Hello there', 'max_duration': 2,
        'stt': {'api_key': 'x'}, 'llm': {'api_key': 'x'}, 'tts': {'api_key': 'x'},
    }
    tts = FakeTTS(push_start_frame=True, push_stop_frames=True, settings=TTSSettings(
        model=None, voice=None, language=None))
    with patch.object(bot, '_build_stt', return_value=IdentityFilter()), \
            patch.object(bot, '_build_llm', return_value=IdentityFilter()), \
            patch.object(bot, '_build_tts', return_value=tts), \
            patch.object(bot, '_summarize', new_callable=AsyncMock, return_value=''):
        await asyncio.wait_for(run_call(FakeWebSocket(), 'leg', 1, odoo), 30)
    assert odoo.post_call_result.await_args.args[1] == 'Agent: Hello there'


@pytest.mark.asyncio
async def test_anthropic_calls_one_tool_per_reply():
    llm = bot._build_llm({'system_prompt': 'Help.', 'llm': {
        'provider': 'anthropic', 'model': 'x', 'api_key': 'x'}})
    # Pipecat drops all but the last tool call of an Anthropic reply.
    with patch.object(llm, '_create_message_stream', autospec=True,
                      side_effect=asyncio.CancelledError) as create, \
            patch.object(FrameProcessor, 'push_frame', autospec=True), \
            pytest.raises(asyncio.CancelledError):
        await llm._process_context(LLMContext([{'role': 'user', 'content': 'Hello'}]))
    assert create.call_args.args[-1]['tool_choice'] == {
        'type': 'auto', 'disable_parallel_tool_use': True}


@pytest.mark.asyncio
@pytest.mark.parametrize('provider, service, rate', [
    ('openai', bot.OpenAITTSService, 24000),
    ('elevenlabs', bot.ElevenLabsTTSService, 16000),
    ('deepgram', bot.DeepgramTTSService, 16000),
])
async def test_end_of_a_reply_leaves_the_mod_audio_fork_buffer(provider, service, rate):
    tts = bot._build_tts({'language': 'en-US', 'tts': {
        'provider': provider, 'model': 'x', 'voice': 'x', 'api_key': 'x',
    }})
    assert isinstance(tts, service)
    tts._sample_rate = rate
    pushed = []

    async def push(_self, frame, _direction=None):
        pushed.append(frame)

    with patch.object(FrameProcessor, 'push_frame', autospec=True, side_effect=push):
        await tts.push_frame(TTSStoppedFrame())
    silence, stopped = pushed
    assert isinstance(stopped, TTSStoppedFrame)
    assert not any(silence.audio)
    # The module's largest block, plus 40 ms that Pipecat's output can hold back.
    assert len(silence.audio) / 2 / rate >= 0.24 + 0.04


@pytest.mark.asyncio
async def test_whole_greeting_is_played_without_a_next_reply():
    websocket = FakeWebSocket()
    packets = []
    websocket.send_bytes = AsyncMock(side_effect=packets.append)

    async def run_tts(_self, _text, context_id):
        yield TTSAudioRawFrame(b'\0\x20' * 27120, 24000, 1, context_id=context_id)

    odoo = AsyncMock()
    odoo.hangup.return_value = {'ok': True}
    odoo.get_agent.return_value = {
        'greeting': 'Hello there', 'max_duration': 30, 'language': 'en-US',
        'stt': {'api_key': 'x'}, 'llm': {'api_key': 'x'},
        'tts': {'provider': 'openai', 'model': 'x', 'voice': 'alloy', 'api_key': 'x'},
    }
    with patch.object(bot, '_build_stt', return_value=IdentityFilter()), \
            patch.object(bot, '_build_llm', return_value=IdentityFilter()), \
            patch.object(bot.OpenAITTSService, 'run_tts', run_tts), \
            patch.object(bot, '_summarize', new_callable=AsyncMock, return_value=''):
        call = asyncio.create_task(run_call(websocket, 'leg', 1, odoo))
        await asyncio.sleep(4)
        await websocket.close()
        await asyncio.wait_for(call, 30)
    # mod_audio_fork releases audio once 3840 samples are waiting (8 kHz call).
    played = waiting = b''
    for packet in packets:
        waiting += packet
        if len(waiting) >= 2 * 3840:
            played, waiting = played + waiting, b''
    # 1.13 seconds of speech.
    assert sum(sample > 4000 for sample in memoryview(played).cast('h')) >= 1.12 * 16000


class GoodbyeLLM(LLMService):
    tools = ('end_call',)
    interrupt = False

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if not isinstance(frame, LLMContextFrame):
            await self.push_frame(frame, direction)
            return
        await self.push_frame(LLMFullResponseStartFrame())
        await self.push_frame(LLMTextFrame('Goodbye.'))
        await self.run_function_calls([FunctionCallFromLLM(
            function_name=tool, tool_call_id=tool, arguments={}, context=frame.context)
            for tool in self.tools])
        await self.push_frame(LLMFullResponseEndFrame())
        if self.interrupt:
            self.create_task(self._interrupt())

    async def _interrupt(self):
        await asyncio.sleep(0.3)
        await self.broadcast_interruption()


async def _run_goodbye(websocket, odoo, *tools, interrupt=False):
    odoo.get_agent.return_value = {
        'greeting': '', 'max_duration': 20, 'transfer': {'enabled': True},
        'stt': {'api_key': 'x'}, 'llm': {'api_key': 'x'}, 'tts': {'api_key': 'x'},
    }
    llm = GoodbyeLLM(settings=LLMSettings(
        model=None, system_instruction=None, temperature=None, max_tokens=None, top_p=None,
        top_k=None, frequency_penalty=None, presence_penalty=None, seed=None,
        filter_incomplete_user_turns=False, user_turn_completion_config=None))
    llm.tools = tools
    llm.interrupt = interrupt
    tts = FakeTTS(push_start_frame=True, push_stop_frames=True, settings=TTSSettings(
        model=None, voice=None, language=None))
    with patch.object(bot, '_build_stt', return_value=IdentityFilter()), \
            patch.object(bot, '_build_llm', return_value=llm), \
            patch.object(bot, '_build_tts', return_value=tts), \
            patch.object(bot, '_summarize', new_callable=AsyncMock, return_value=''):
        await asyncio.wait_for(run_call(websocket, 'leg', 1, odoo), 30)


@pytest.mark.asyncio
async def test_goodbye_is_played_before_hangup():
    websocket = FakeWebSocket()
    sent_at_hangup = []

    async def hangup(_uuid):
        sent_at_hangup.append(websocket.audio_bytes)
        return {'ok': True}

    odoo = AsyncMock()
    odoo.hangup.side_effect = hangup
    await _run_goodbye(websocket, odoo, 'end_call')
    assert len(sent_at_hangup) == 1
    # The whole second of speech, not only the part before the output buffers.
    assert sent_at_hangup[0] >= 32000
    assert odoo.post_call_result.await_args.args[1] == 'Agent: Goodbye.'


@pytest.mark.asyncio
@pytest.mark.parametrize('stop_closes_socket', [True, False])
async def test_announcement_is_played_before_transfer(stop_closes_socket):
    websocket = FakeWebSocket()
    sent_at_transfer = []

    async def transfer(_uuid, _agent_id):
        sent_at_transfer.append(websocket.audio_bytes)
        if stop_closes_socket:
            # Stopping the fork closes the socket before Odoo replies.
            await websocket.close()
            await asyncio.sleep(0.1)
        return {'ok': True}

    odoo = AsyncMock()
    odoo.transfer.side_effect = transfer
    await _run_goodbye(websocket, odoo, 'transfer_to_human')
    assert len(sent_at_transfer) == 1
    assert sent_at_transfer[0] >= 32000
    odoo.hangup.assert_not_awaited()
    assert odoo.post_call_result.await_args.args[1] == 'Agent: Goodbye.'


@pytest.mark.asyncio
@pytest.mark.parametrize('tools', [
    ('transfer_to_human', 'end_call'), ('end_call', 'transfer_to_human'),
])
async def test_transfer_wins_over_end_call_in_the_same_reply(tools):
    websocket = FakeWebSocket()
    sent_at_transfer = []

    async def transfer(_uuid, _agent_id):
        sent_at_transfer.append(websocket.audio_bytes)
        return {'ok': True}

    odoo = AsyncMock()
    odoo.transfer.side_effect = transfer
    await _run_goodbye(websocket, odoo, *tools)
    assert len(sent_at_transfer) == 1
    assert sent_at_transfer[0] >= 32000
    odoo.hangup.assert_not_awaited()


@pytest.mark.asyncio
async def test_caller_who_interrupts_the_announcement_is_transferred():
    websocket = FakeWebSocket()
    sent_at_transfer = []

    async def transfer(_uuid, _agent_id):
        sent_at_transfer.append(websocket.audio_bytes)
        await websocket.close()
        return {'ok': True}

    odoo = AsyncMock()
    odoo.transfer.side_effect = transfer
    await _run_goodbye(websocket, odoo, 'transfer_to_human', interrupt=True)
    assert len(sent_at_transfer) == 1
    # The rest of the announcement is dropped.
    assert sent_at_transfer[0] < 32000
    odoo.hangup.assert_not_awaited()


def test_health_rejects_a_token_with_other_characters():
    settings = SimpleNamespace(pipecat_service_token='t' * 24)
    with TestClient(build_app(settings)) as client:
        for token, status in (('t' * 24, 200), ('\xe9' * 24, 401)):
            response = client.get(
                '/health', headers={'Authorization': 'Bearer {}'.format(token).encode('latin-1')})
            assert response.status_code == status


def test_info_level_keeps_conversations_out_of_the_log(capsys):
    from connect_pipecat_service.__main__ import configure_logging
    configure_logging('INFO')
    pipecat_logger.debug('Generating chat from context')
    pipecat_logger.info('Sending killAudio')
    output = capsys.readouterr().err
    assert 'Sending killAudio' in output
    assert 'Generating chat' not in output


@pytest.mark.parametrize('name, level', [
    ('warn', logging.WARNING), ('DEBUG', logging.DEBUG), ('verbose', logging.INFO),
])
def test_log_level_names_do_not_stop_the_service(name, level):
    from connect_pipecat_service.__main__ import parse_level
    assert parse_level(name) == level
    uvicorn.Config(None, log_level=parse_level(name))


def test_service_token_ignores_surrounding_spaces():
    settings = ServiceSettings(
        ODOO_URL='https://odoo.invalid ', PIPECAT_SERVICE_TOKEN=' {}\n'.format('t' * 24))
    assert settings.pipecat_service_token == 't' * 24
    assert settings.odoo_url == 'https://odoo.invalid'


@pytest.mark.parametrize('code, expected', [
    ('de-DE', 'de'), ('es-MX', 'es'), ('pt-BR', 'pt-BR'), ('en-US', 'en-US'), ('nl-BE', 'nl-BE'),
])
def test_deepgram_receives_published_language_codes(code, expected):
    stt = bot._build_stt({'language': code, 'stt': {
        'provider': 'deepgram', 'model': 'nova-3-general', 'api_key': 'x',
    }})
    assert stt._build_connect_kwargs()['language'] == expected


@pytest.mark.asyncio
async def test_deepgram_waits_between_failed_connections():
    attempts = []

    class Rejected:
        async def __aenter__(self):
            attempts.append(1)
            await asyncio.sleep(0)
            raise RuntimeError('401')

        async def __aexit__(self, *args):
            pass

    with patch.object(AsyncV1Client, 'connect', autospec=True, side_effect=lambda *a, **kw: Rejected()):
        stt = bot._build_stt({'language': 'en-US', 'stt': {
            'provider': 'deepgram', 'model': 'nova-3-general', 'api_key': 'x',
        }})
        task = asyncio.create_task(stt._connection_handler())
        await asyncio.sleep(0.1)
        assert len(attempts) == 1
        await asyncio.sleep(bot.DEEPGRAM_RETRY_DELAY)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(attempts) == 2


def test_openai_speech_uses_its_native_sample_rate():
    tts = bot._build_tts({'language': 'en-US', 'tts': {
        'provider': 'openai', 'model': 'gpt-4o-mini-tts', 'voice': 'alloy', 'api_key': 'x',
    }})
    assert tts._init_sample_rate == 24000


@pytest.mark.asyncio
async def test_summary_request_leaves_temperature_to_the_model():
    # GPT-5 and o-series models reject any explicit temperature but the default.
    reply = httpx.Response(
        200, request=httpx.Request('POST', 'https://api.invalid'),
        json={'choices': [{'message': {'content': ' Done. '}}]})
    config = {'llm': {'provider': 'openai', 'model': 'gpt-5-mini', 'api_key': 'x'}}
    with patch.object(httpx.AsyncClient, 'post', new_callable=AsyncMock, return_value=reply) as post:
        assert await bot._summarize(config, 'Caller: Hello') == 'Done.'
    assert 'temperature' not in post.await_args.kwargs['json']


@pytest.mark.asyncio
async def test_anthropic_summary_leaves_room_for_thinking():
    # Thinking is part of max_tokens. A small limit can leave no summary text.
    reply = httpx.Response(
        200, request=httpx.Request('POST', 'https://api.invalid'),
        json={'content': [{'type': 'thinking', 'thinking': ''}, {'type': 'text', 'text': ' Done. '}]})
    config = {'llm': {'provider': 'anthropic', 'model': 'claude-sonnet-5-5', 'api_key': 'x'}}
    with patch.object(httpx.AsyncClient, 'post', new_callable=AsyncMock, return_value=reply) as post:
        assert await bot._summarize(config, 'Caller: Hello') == 'Done.'
    assert post.await_args.kwargs['json']['max_tokens'] >= 4096
