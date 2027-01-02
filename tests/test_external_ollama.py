import contextlib
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import card, cli, hardware, library, ollama, paths, services, setup, share
from core.platform.linux import Linux


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux external Ollama policy')
class ExternalOllama(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.selection = Path(temp.name, 'external-ollama.json')
        port = socket.socket()
        self.addCleanup(port.close)
        port.bind(('127.0.0.1', 0))  # reserve without listening
        state = patch.multiple(paths, STATE=temp.name, LOGS=temp.name, LIB=temp.name,
                               OLLAMA_PORT=port.getsockname()[1])
        state.start()
        self.addCleanup(state.stop)

    def select(self):
        self.selection.write_text('{"main":"qwen2.5:14b"}')

    def test_only_absence_means_managed(self):
        self.assertIsNone(ollama.external_model())
        for data in ('{', 'null', '{}', '{"main":1}', '{"main":""}', '{"main":"a b"}', '{"main":"a:"}'):
            self.selection.write_text(data)
            with self.assertRaisesRegex(ollama.ExternalError, 'external-ollama.json'):
                ollama.external_model()
        self.selection.unlink()
        self.selection.symlink_to('missing')
        with self.assertRaises(ollama.ExternalError):
            ollama.external_model()

    def test_selection_survives_restart(self):
        self.select()
        out = subprocess.check_output([sys.executable, '-B', '-c',
                                       'from core.ollama import external_model; print(external_model())'],
                                      env={'LOCALLLM_STATE': paths.STATE}, text=True)
        self.assertEqual(out.strip(), 'qwen2.5:14b')

    def test_panel_job_keeps_relative_state_from_launch_directory(self):
        self.select()
        state = self.selection.parent
        script = '''
import sys
from unittest.mock import patch
with patch('os.makedirs'):
    from panel.server import Job
job = Job('selection', 'Selection', [sys.executable, '-B', '-c',
          'from core.ollama import external_model; print(external_model())'])
job.run()
print(*job.lines)
'''
        out = subprocess.check_output([sys.executable, '-B', '-c', script], cwd=state.parent,
                                      env={'PYTHONPATH': paths.ROOT, 'LOCALLLM_STATE': state.name}, text=True)
        self.assertEqual(out.strip(), 'qwen2.5:14b')

    def test_exact_tags(self):
        self.assertFalse(ollama.has_tag('qwen3:4b', {'qwen3:4b-extra'}))
        self.assertTrue(ollama.has_tag('nomic-embed-text', {'nomic-embed-text:latest'}))
        self.assertTrue(ollama.has_tag('chat:latest', {'chat'}))
        self.assertFalse(ollama.has_tag('chat', {'chat:2'}))

    def test_inventory_requires_both_models(self):
        for data in (None, {}, {'models': {}}, {'models': [{}]}, {'models': [{'name': 1}]}):
            with self.assertRaisesRegex(ollama.ExternalError, '/api/tags'):
                ollama.validate_tags('chat', data)
        for names, missing in [(['chat'], 'nomic-embed-text'), (['nomic-embed-text'], 'chat')]:
            with self.assertRaisesRegex(ollama.ExternalError, missing):
                ollama.validate_tags('chat', {'models': [{'name': n} for n in names]})
        ollama.validate_tags('chat', {'models': [{'name': 'chat:latest'}, {'name': 'nomic-embed-text:latest'}]})

    def test_closed_port(self):
        with self.assertRaisesRegex(ollama.ExternalError, f'127.0.0.1:{paths.OLLAMA_PORT}'):
            ollama.check_external('chat')

    def test_unavailable_stops_before_install_or_start(self):
        self.select()
        with patch.object(Linux, 'install_prerequisites', side_effect=AssertionError('install')), \
             patch.object(services, 'online', side_effect=AssertionError('network')):
            for command in ('setup', 'start'):
                with self.subTest(command=command), contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(cli.main([command]), 1)
                    self.assertIn(f'127.0.0.1:{paths.OLLAMA_PORT}', output.getvalue())

    def test_status_reports_external_failure_without_cli(self):
        self.select()
        with patch.object(library, 'downloading', return_value=False), patch.object(services, 'http_ok', return_value=False), \
             patch.object(services, 'capture', side_effect=AssertionError('CLI')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(['status']), 1)
            self.assertIn('qwen2.5:14b', output.getvalue())
            self.assertIn('/api/tags', output.getvalue())

    def test_sync_skips_model_refresh(self):
        self.select()
        with patch.object(library, 'download'), patch.object(library, 'UPDATED_FLAG', paths.STATE + '/updated'), \
             patch.object(services, 'capture', side_effect=AssertionError('CLI')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(services.sync(), 0)
            self.assertIn('external', output.getvalue().lower())

    def test_linux_lifecycle_and_pulls_are_disabled(self):
        self.select()
        linux = Linux()
        with patch.object(linux, '_has_service', side_effect=AssertionError('systemctl')), \
             patch('core.util.http_ok', side_effect=AssertionError('probe')), \
             patch.object(hardware, 'plan', side_effect=AssertionError('managed plan')), \
             patch.object(card, 'ollama_models_dir', side_effect=AssertionError('managed storage')):
            linux.configure_ollama({})
            linux.start_ollama()
            linux.restart_ollama()
            setup.pull_models()
            self.assertFalse(card.ensure_card_models())
            self.assertFalse(Path(paths.LOGS, 'ollama.env').exists())

    def test_no_cli_required_only_for_external(self):
        linux = Linux()
        with patch('core.platform.linux.APT_PACKAGES', []), \
             patch('core.platform.linux.which', side_effect={'uv': '/bin/uv', 'ollama': None}.get), \
             patch('os.isatty', return_value=False), patch.object(linux, '_ensure_bwrap'), \
             patch('core.platform.linux.capture', return_value=(0, 'NVIDIA Corporation')), \
             patch.object(linux, 'kiwix_serve', return_value='/bin/kiwix-serve'), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(linux.install_prerequisites())
            self.assertIn('Installing Ollama', output.getvalue())
            self.assertIn('ubuntu-drivers install', output.getvalue())
            self.select()
            output.seek(0)
            output.truncate()
            self.assertTrue(linux.install_prerequisites())
            self.assertEqual(output.getvalue(), '')

    def test_no_unscoped_desktop_launchers(self):
        self.select()
        with patch('os.makedirs', side_effect=AssertionError('desktop install')), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertTrue(Linux().build_tray_app())
            self.assertIn('LOCALLLM_STATE', output.getvalue())

    def test_panel_refuses_mutations(self):
        self.select()
        with patch('os.makedirs'):
            from panel import server
        with patch.object(server, 'start_job', side_effect=AssertionError('job')), \
             patch.object(subprocess, 'run', side_effect=AssertionError('CLI')):
            for action in ('pull', 'remove'):
                with self.subTest(action=action), contextlib.ExitStack() as stack:
                    client, handler = map(stack.enter_context, socket.socketpair())
                    body = json.dumps({'name': 'qwen2.5:14b'})
                    client.sendall((f'POST /api/models/{action} HTTP/1.0\r\nHost: localhost:{server.PORT}\r\n'
                                    f'X-Token: {server.TOKEN}\r\nContent-Length: {len(body)}\r\n\r\n{body}').encode())
                    server.Handler(handler, ('127.0.0.1', 0), None)
                    handler.shutdown(socket.SHUT_WR)
                    with client.makefile('rb') as stream:
                        response = stream.read()
                    self.assertIn(b'403', response.splitlines()[0])
                    self.assertIn(b'external', response.lower())

    def test_selection_is_local_not_shared(self):
        self.assertTrue(share._skip('external-ollama.json'))

    def test_managed_preferences_unchanged(self):
        prefs = Path(paths.STATE, 'models.json')
        prefs.write_text('{"models":{"main":"managed:1"}}')
        with patch.object(hardware, 'MODELS_FILE', str(prefs)):
            self.assertEqual(hardware.recommended()[0]['name'], 'managed:1')
            self.select()
            self.assertEqual(hardware.recommended()[0]['name'], 'qwen2.5:14b')
            self.assertEqual(hardware.chosen()['main'], 'managed:1')

    def test_no_unscoped_monthly_sync(self):
        self.select()
        with patch('os.makedirs', side_effect=AssertionError('timer')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(['schedule', 'on']), 1)
            self.assertIn('LOCALLLM_STATE', output.getvalue())

    def test_coding_setup_checks_external_coder_before_install(self):
        self.select()
        with patch('core.platform.linux_sandbox.bwrap', return_value='/usr/bin/bwrap'), \
             patch('core.coding.online', side_effect=AssertionError('network')), \
             patch.object(hardware, 'coder_model', return_value='ollama/coder:1'), \
             patch.object(paths, 'WORKSPACE', paths.STATE), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(['coding-setup']), 1)
            self.assertIn('/api/tags', output.getvalue())

    def test_panel_uses_selected_models_not_managed_plan(self):
        self.select()
        with patch.object(hardware, 'plan', side_effect=AssertionError('managed plan')):
            self.assertEqual({m['name'] for m in hardware.recommended()}, {'qwen2.5:14b', 'nomic-embed-text'})
