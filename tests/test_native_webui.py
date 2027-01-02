"""Native WebUI command and terminal safety boundaries; no server required."""
from pathlib import Path
import subprocess
import sys
import unittest

from core import services, setup


class NativeCommands(unittest.TestCase):
    def test_cache_and_relaunch_use_same_isolated_environment(self):
        prefix = ['uvx', '--python', '3.11', '--from', 'open-webui==0.14.3', 'python', '-I']
        cache = setup.webui_prefetch('uvx', 'linux', False)
        self.assertEqual(cache[:len(prefix)], prefix)
        self.assertNotIn('serve', cache)
        for online in (False, True):
            command = services.webui_command('uvx', 'linux', False, online)
            expected = prefix if online else ['uvx', '--offline', *prefix[1:]]
            self.assertEqual(command[:len(expected)], expected)
            script = Path(command[len(expected)])
            self.assertEqual(script, Path(services.__file__).with_name('native_webui.py'))
            self.assertTrue(script.is_file())
            self.assertEqual(command[len(expected) + 1:], ['--open-webui-port', '3000'])

    def test_worker_remains_matchable_by_stop_after_uvx_exits(self):
        command = services.webui_command('uvx', 'linux', False, False)
        worker = command[command.index('python'):]
        self.assertIn('open-webui', ' '.join(worker))

    def test_isolated_launcher_rejects_frozen_download_permission_before_importing_webui(self):
        command = services.webui_command('uvx', 'linux', False, False)
        args = command[command.index('python') + 1:]
        result = subprocess.run([sys.executable, *args, '--online'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('unrecognized arguments', result.stderr)

    def test_other_launchers_do_not_load_native_hook(self):
        for platform, compose in [('darwin', False), ('linux', True)]:
            self.assertEqual(setup.webui_prefetch('uvx', platform, compose),
                             ['uvx', '--python', '3.11', 'open-webui@latest', '--help'])
            for online in (True, False):
                prefix = ['uvx'] if online else ['uvx', '--offline']
                self.assertEqual(services.webui_command('uvx', platform, compose, online),
                                 [*prefix, '--python', '3.11', 'open-webui@latest' if online else 'open-webui',
                                  'serve', '--host', '127.0.0.1', '--port', '3000'])


class TerminalGate(unittest.IsolatedAsyncioTestCase):
    def test_only_verified_native_runtime_can_install(self):
        from core.native_webui import supported
        self.assertTrue(supported('0.14.3', 'linux', False))
        for version in (None, '', '0.14.2', '0.14.4', '0.14.3.dev1'):
            self.assertFalse(supported(version, 'linux', False))
        self.assertFalse(supported('0.14.3', 'linux', True))
        self.assertFalse(supported('0.14.3', 'darwin', False))

    async def test_unavailable_hook_denies_machine_requests_not_chat(self):
        from core.native_webui import chat_only
        for path, expected in [('/api/v1/configs/machines', 503),
                               ('/api/v1/configs/machines/local/provision', 503),
                               ('/api/v1/terminals/health', 503),
                               ('/api/chat/completions', 204), ('/health', 204)]:
            messages = []

            async def send(message):
                messages.append(message)

            async def empty_response(scope, receive, send):
                await send({'type': 'http.response.start', 'status': 204})
                await send({'type': 'http.response.body', 'body': b''})

            await chat_only(empty_response)({'type': 'http', 'path': path}, None, send)
            self.assertEqual(messages[0]['status'], expected, path)
