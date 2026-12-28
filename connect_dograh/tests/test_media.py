import asyncio
import importlib.util
import inspect
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import skipIf
from unittest.mock import AsyncMock, MagicMock, patch

from odoo.tests import TransactionCase, tagged

from ..deploy.media import outbound_media_url, resolve_call_uuid
from ..deploy.register_freeswitch_provider import main as register_provider

DEPLOY = Path(__file__).parents[1] / 'deploy'


@tagged('post_install', '-at_install', 'connect_dograh')
class TestDograhMedia(TransactionCase):

    def test_dograh_scope_versions(self):
        for key in ('organization_id', 'user_id'):
            self.assertEqual(
                outbound_media_url('wss://dograh.example.com/', 3, {'workflow_id': 1, key: 2}),
                'wss://dograh.example.com/api/v1/telephony/ws/1/2/3')
        with self.assertRaises(ValueError):
            outbound_media_url('wss://dograh.example.com', 3, {'workflow_id': 1})

    def test_wait_for_outbound_metadata(self):
        get_run = AsyncMock(side_effect=[
            SimpleNamespace(gathered_context=None),
            SimpleNamespace(gathered_context={'call_id': 'uuid-1'}),
        ])
        result = asyncio.run(resolve_call_uuid(get_run, 3, {'user_id': 2}))
        self.assertEqual(result, 'uuid-1')
        self.assertEqual(get_run.await_count, 2)
        get_run.assert_awaited_with(3, user_id=2)

    def test_missing_run_rejected(self):
        with self.assertRaises(ValueError):
            asyncio.run(resolve_call_uuid(AsyncMock(return_value=None), 3, {'organization_id': 2}))


@tagged('post_install', '-at_install', 'connect_dograh')
class TestDograhProvider(TransactionCase):
    """The provider runs inside Dograh, so its imports are replaced here."""

    def setUp(self):
        super().setUp()
        names = (
            'aiohttp', 'fastapi', 'loguru', 'api', 'api.db', 'api.utils',
            'api.utils.common', 'api.services', 'api.services.telephony',
            'api.services.telephony.base', 'api.services.telephony.status_processor',
            'api.services.pipecat', 'api.services.pipecat.run_pipeline',
            'dograh_fs', 'dograh_fs.media', 'dograh_fs.strategies',
        )
        self.modules = {name: MagicMock() for name in names}
        self.modules['api.services.telephony.base'].TelephonyProvider = object
        patcher = patch.dict(sys.modules, self.modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        spec = importlib.util.spec_from_file_location(
            'dograh_fs.provider', DEPLOY / 'providers/freeswitch/provider.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.provider = self.module.FreeswitchProvider({
            'account_id': 'odoo', 'odoo_url': 'https://odoo.example.com',
            'service_token': 'token'})
        self.db = self.modules['api.db'].db_client
        processor = self.modules['api.services.telephony.status_processor']
        processor.StatusCallbackRequest = SimpleNamespace
        self.report = processor._process_status_update = AsyncMock()

    def _initiate_call(self, reply, **kwargs):
        self.modules['api.utils.common'].get_backend_endpoints = AsyncMock(
            return_value=('https://dograh.example.com', 'wss://dograh.example.com'))
        self.db.update_workflow_run = AsyncMock()
        response = MagicMock(status=200)
        response.text = AsyncMock(return_value=json.dumps(reply))
        session = MagicMock()
        session.post.return_value.__aenter__.return_value = response
        client = self.modules['aiohttp'].ClientSession
        client.return_value.__aenter__.return_value = session
        asyncio.run(self.provider.initiate_call(
            '+37120000001', '', workflow_run_id=3, **kwargs))
        return self.modules['api.services.telephony.base'].CallInitiationResult.call_args[1]

    def test_originate_stores_the_channel_on_the_run(self):
        self._initiate_call({'call_uuid': 'uuid-1'})
        self.db.update_workflow_run.assert_awaited_once_with(
            run_id=3, gathered_context={'call_id': 'uuid-1'})

    def test_originate_reports_the_presented_caller_id(self):
        # Odoo replaces an extension, or presents no number without a default.
        for reply, expected in (
                ({'from_number': '+37167777777'}, '+37167777777'),
                ({'from_number': ''}, ''),
                ({}, '9001')):
            with self.subTest(reply=reply):
                result = self._initiate_call(
                    dict(reply, call_uuid='uuid-1'), from_number='9001')
                self.assertEqual(result['caller_number'], expected)

    def test_ended_call_reports_its_outcome(self):
        self.module.resolve_call_uuid = AsyncMock(return_value='uuid-1')
        control = self.modules['dograh_fs.strategies'].OdooHangupStrategy.return_value
        control.connected = AsyncMock(return_value=True)
        control.execute_hangup = AsyncMock(return_value=True)
        run = self.modules['api.services.pipecat.run_pipeline']
        run.run_pipeline_telephony = AsyncMock(side_effect=[None, RuntimeError('dropped')])
        # Python 3.10 cannot inspect an AsyncMock.
        run.run_pipeline_telephony.__signature__ = inspect.Signature()
        asyncio.run(self.provider.handle_websocket(MagicMock(), 1, 2, 3))
        self.report.assert_awaited_once_with(
            3, SimpleNamespace(call_id='uuid-1', status='completed'))
        with self.assertRaises(RuntimeError):
            asyncio.run(self.provider.handle_websocket(MagicMock(), 1, 2, 4))
        self.report.assert_awaited_with(
            4, SimpleNamespace(call_id='uuid-1', status='completed'))
        control.connected.return_value = False
        with self.assertRaises(RuntimeError):
            asyncio.run(self.provider.handle_websocket(MagicMock(), 1, 2, 5))
        self.report.assert_awaited_with(
            5, SimpleNamespace(call_id='uuid-1', status='failed'))
        self.module.resolve_call_uuid.side_effect = ValueError('no channel')
        with self.assertRaises(ValueError):
            asyncio.run(self.provider.handle_websocket(MagicMock(), 1, 2, 6))
        self.report.assert_awaited_with(6, SimpleNamespace(call_id='', status='failed'))

    @skipIf(sys.version_info < (3, 10), 'Dograh runs the serializer on a newer Python')
    def test_hangup_waits_for_the_last_words(self):
        names = ('pipecat', 'pipecat.audio', 'pipecat.audio.utils', 'pipecat.frames',
                 'pipecat.frames.frames', 'pipecat.serializers',
                 'pipecat.serializers.base_serializer', 'pipecat.serializers.call_strategies')
        modules = {name: MagicMock() for name in names}
        frames = modules['pipecat.frames.frames']
        for name in ('AudioRawFrame', 'CancelFrame', 'EndFrame', 'InterruptionFrame'):
            setattr(frames, name, type(name, (), {}))

        class FrameSerializer:
            class InputParams:
                pass

            def __init__(self, params):
                pass

        modules['pipecat.serializers.base_serializer'].FrameSerializer = FrameSerializer
        spec = importlib.util.spec_from_file_location(
            'dograh_fs.serializers', DEPLOY / 'providers/freeswitch/serializers.py')
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(module)
        for frame, steps in ((frames.EndFrame(), ['sleep', 'hangup']),
                             (frames.CancelFrame(), ['hangup'])):
            with self.subTest(frame=type(frame).__name__):
                done = []
                strategy = MagicMock()
                strategy.execute_hangup = AsyncMock(
                    side_effect=lambda context: done.append('hangup') or True)
                serializer = module.FreeswitchFrameSerializer(
                    'uuid-1', 'https://odoo.example.com', 'token', strategy)
                with patch.object(module, 'asyncio') as fake_asyncio:
                    fake_asyncio.sleep = AsyncMock(
                        side_effect=lambda delay: done.append('sleep'))
                    asyncio.run(serializer.serialize(frame))
                    asyncio.run(serializer.serialize(frame))
                self.assertEqual(done, steps)

    def test_overlay_build_rejects_missing_abstract_methods(self):
        with tempfile.TemporaryDirectory() as root:
            telephony = Path(root) / 'api/services/telephony'
            package = telephony / 'providers/freeswitch'
            package.mkdir(parents=True)
            (Path(root) / 'api/schemas').mkdir(parents=True)
            (Path(root) / 'api/schemas/telephony_config.py').touch()
            (telephony / 'providers/__init__.py').touch()
            (package / '__init__.py').touch()
            (package / 'provider.py').write_text(
                (DEPLOY / 'providers/freeswitch/provider.py').read_text())
            (telephony / 'base.py').write_text(
                'class TelephonyProvider(ABC):\n'
                '    @abstractmethod\n'
                '    async def initiate_call(self): ...\n'
                '    @abstractmethod\n'
                '    async def future_method(self): ...\n')
            with patch.object(sys, 'argv', ['register', root]), \
                    self.assertRaisesRegex(SystemExit, r"\['future_method'\]"):
                register_provider()
