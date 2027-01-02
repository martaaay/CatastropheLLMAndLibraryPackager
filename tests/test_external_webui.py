import contextlib
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import ollama, paths, services


spec = importlib.util.spec_from_file_location('webui', Path(paths.ROOT, 'configure-webui.py'))
webui = importlib.util.module_from_spec(spec)
with patch.object(sys, 'path', sys.path.copy()):
    spec.loader.exec_module(webui)

LOCAL = 'http://127.0.0.1:11434'
CONFIG = dict(ENABLE_OLLAMA_API=True, OLLAMA_BASE_URLS=[LOCAL], OLLAMA_API_CONFIGS={})


class ExternalWebUI(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        logs = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(paths, 'LOGS', logs))
        stack.enter_context(patch.object(sys, 'argv', ['configure-webui.py']))
        stack.enter_context(patch.object(ollama, 'external_model', return_value='chat'))
        stack.enter_context(patch.object(ollama, 'check_external'))
        stack.enter_context(patch.object(webui, 'wait_for_webui', return_value=True))
        stack.enter_context(patch.object(webui, 'req', side_effect=self.request))
        stack.enter_context(patch.object(webui, 'install_sidebar_link', side_effect=self.sidebar))
        self.output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.events = []

    def request(self, method, path, body=None, token=None):
        self.events.append((method, path))
        if path == '/api/v1/auths/signin':
            return 200, {'token': 'private-token'}
        if path == '/ollama/config' and token == 'private-token':
            if isinstance(self.response, Exception):
                raise self.response
            return self.response
        self.fail('Unexpected WebUI operation')

    def sidebar(self):
        if not getattr(self, 'expect_sidebar', False):
            self.fail('Sidebar written before verifying connection')
        self.events.append('sidebar')
        raise StopIteration

    def test_authenticated_check_precedes_first_write(self):
        self.expect_sidebar = True
        for host in ('localhost', '127.0.0.1'):
            for suffix in ('', '/'):
                self.events.clear()
                self.response = 200, dict(CONFIG, OLLAMA_BASE_URLS=[f'http://{host}:11434{suffix}'])
                with self.assertRaises(StopIteration):
                    webui.main()
                self.assertEqual(self.events, [('POST', '/api/v1/auths/signin'),
                                               ('GET', '/ollama/config'), 'sidebar'])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Ubuntu terminal check')
    def test_failed_start_invalidates_terminal_check(self):
        record = Path(paths.LOGS, 'terminal-check')
        record.write_bytes(b'on:verified sandbox')
        self.response = 403, {}
        self.assertEqual(webui.main(), 1)
        self.assertFalse(record.exists())
        self.assertIn('Ollama', self.output.getvalue())

    def test_unverified_connection_stops_without_disclosure(self):
        for response in [(403, CONFIG), OSError('private-error'), (200, None), (200, {}),
                         (200, dict(CONFIG, ENABLE_OLLAMA_API=False)),
                         (200, dict(CONFIG, OLLAMA_BASE_URLS=[LOCAL, LOCAL])),
                         (200, dict(CONFIG, OLLAMA_BASE_URLS=['http://private-host:11434'])),
                         (200, dict(CONFIG, OLLAMA_BASE_URLS=[LOCAL + '/proxy'])),
                         (200, dict(CONFIG, OLLAMA_API_CONFIGS={'0': {'url': 'private-url'}})),
                         (200, dict(CONFIG, OLLAMA_API_CONFIGS={'0': {'enable': False}}))]:
            self.response = response
            self.events.clear()
            self.assertEqual(webui.main(), 1)
            self.assertEqual(self.events, [('POST', '/api/v1/auths/signin'), ('GET', '/ollama/config')])
        self.assertIn('Ollama', self.output.getvalue())
        self.assertNotIn('private', self.output.getvalue())

    def test_start_propagates_failure_before_browser(self):
        with patch.object(paths, 'ensure_dirs'), patch.dict(os.environ, LOCALLLM_NO_BROWSER=''), \
             patch.multiple(services, online=lambda: False, start_library=lambda: None,
                            start_chat=lambda online: True, write_workspace_shell=lambda: None,
                            run=lambda *args, **kwargs: 1,
                            current=lambda: self.fail('Unexpected platform/browser action')):
            self.assertEqual(services.start(), 1)
