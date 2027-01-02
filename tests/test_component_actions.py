import io
import itertools
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from core import cli, coding, components, hardware, library, paths, services, setup
from core.platform import linux


@unittest.skipUnless(sys.platform.startswith('linux'), 'Ubuntu component policy')
class ComponentActions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.models = self.root / 'models.json'
        self.config = self.root / 'opencode.json'
        self.config.write_text('{}')
        self.hw = {'gpu': 'test', 'gpu_gb': 44, 'ram_gb': 64}
        self.enterContext(patch.multiple(paths, STATE=tmp.name, LOGS=tmp.name, BIN=tmp.name, LIB=tmp.name,
                                         OPENCODE_CONFIG=str(self.config)))
        self.enterContext(patch.multiple(hardware, MODELS_FILE=str(self.models), detect=lambda: self.hw))
        self.enterContext(patch.dict(os.environ, {'HOME': tmp.name, 'LOCALLLM_STATE': tmp.name}, clear=True))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def test_start_respects_terminal_choice_independently_of_coding(self):
        selection = self.root / 'components.json'
        selection.write_text('{"coding":false}')
        self.assertTrue(cli.component_choices('start')['terminal'])
        selection.write_text('{"terminal":false}')
        self.assertFalse(cli.component_choices('start')['terminal'])

    def test_coding_off_keeps_chat(self):
        components.save({'coding': False})
        for gb in (44, 20, 14, 7, 0):
            with self.subTest(gb=gb):
                self.assertEqual(set(hardware.plan(dict(self.hw, gpu_gb=gb))['roles']), {'main', 'embed'})
        saved = {'main': 'chat', 'coder': 'custom', 'autocomplete': 'short', 'embed': 'embed'}
        self.models.write_text(json.dumps({'models': saved}))
        self.assertEqual(hardware.chosen(), {'main': 'chat', 'embed': 'embed'})
        self.assertEqual([m['name'] for m in hardware.recommended()], ['chat', 'embed'])
        hardware.save(saved, hardware.plan())
        self.assertEqual(self.config.read_text(), '{}')

    def test_auto_selection(self):
        components.save({'coding': False})
        tags = ['qwen3:30b', 'qwen3-coder:30b', 'nomic-embed-text:latest', 'qwen2.5-coder:1.5b']
        inventory = json.dumps({'models': [{'name': t} for t in tags]})
        with patch('core.util.http_ok', return_value=True), \
             patch('urllib.request.urlopen', side_effect=lambda *a, **kw: io.StringIO(inventory)):
            want = {'main': 'qwen3:30b', 'embed': 'nomic-embed-text'}
            self.assertEqual(hardware.auto_choose(), want)
            self.assertEqual(self.config.read_text(), '{}')
            self.models.write_text(json.dumps({'models': dict(want, coder='qwen3-coder:30b')}))
            self.assertEqual(hardware.auto_choose(), want)
            components.save({'coding': True})
            self.assertIn('coder', hardware.auto_choose())

    def test_managed_partial_selection_survives_start(self):
        saved = {'main': 'personal:1'}
        self.models.write_text(json.dumps({'models': saved}))
        inventory = '{"models":[{"name":"personal:1"},{"name":"qwen3:30b"}]}'
        with patch('core.util.http_ok', return_value=True), \
             patch('urllib.request.urlopen', return_value=io.StringIO(inventory)):
            self.assertEqual(hardware.auto_choose(), saved)
        self.assertEqual(hardware.chosen(), saved)

    def test_pull_fallback_and_retry(self):
        components.save({'coding': False})
        pulls = []

        def command(argv):
            if argv[1] == 'pull':
                pulls.append(argv[2])
                return int(argv[2] == 'qwen4:35b-a3b')
            return 0

        with patch.object(setup, 'run', command):
            setup.pull_models()
            setup.pull_models()
        self.assertEqual(pulls, ['qwen4:35b-a3b', 'qwen3.6:35b', 'nomic-embed-text'] * 2)
        self.assertEqual(self.config.read_text(), '{}')

    def test_sync_preserves_shared_and_unrelated_models(self):
        self.models.write_text(json.dumps({'models': {'main': 'shared', 'coder': 'shared:latest',
                                                     'autocomplete': 'custom'}}))
        self.config.write_text('{"model":"ollama/custom-agent","small_model":"ollama/short:1"}')
        tags = ['shared:latest', 'custom-agent:latest', 'short:1', 'custom:latest', 'qwen3-coder:30b', 'qwen2.5-coder:1.5b', 'other:1']
        for enabled in (True, False):
            if not enabled:
                components.save({'coding': False})
            pulls = []
            with patch.object(library, 'download', return_value=0), \
                 patch.object(library, 'UPDATED_FLAG', str(self.root / 'updated')), \
                 patch.object(services, 'capture', return_value=(0, 'NAME\n' + '\n'.join(tags))), \
                 patch.object(services, 'run', lambda cmd: pulls.append(cmd[-1])):
                self.assertEqual(services.sync(), 0)
            self.assertEqual(pulls, tags if enabled else ['shared:latest', 'other:1'])

    def test_direct_actions(self):
        components.save({'coding': False})
        for cmd in ('code', 'coding-setup', 'open-code'):
            with self.subTest(cmd=cmd):
                result = subprocess.run([sys.executable, '-B', '-c',
                                         'from core import cli; import core.coding as c; '
                                         'c.online = lambda *args: False; c.which = lambda name: None; '
                                         'c.current().open_terminal = lambda *a, **kw: None; '
                                         f'raise SystemExit(cli.main([{cmd!r}]))'],
                                        text=True, capture_output=True)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('components.json', result.stdout)
                self.assertIn('bash setup.sh --skip-coding', result.stdout)
                self.assertFalse((self.root / 'workspace').exists())

    def test_missing_bwrap_before_network(self):
        workspace = self.root / 'workspace'
        for external in (False, True):
            with self.subTest(external=external), patch.object(paths, 'WORKSPACE', str(workspace)), \
                 patch.dict(os.environ, PATH=str(self.root)), redirect_stdout(io.StringIO()) as output, \
                 patch.object(coding.ollama, 'check_external', side_effect=AssertionError('HTTP validation')), \
                 patch.object(coding, 'online', side_effect=AssertionError('network')):
                if external:
                    (self.root / 'external-ollama.json').write_text('{"main":"qwen2.5:14b"}')
                self.assertEqual(coding.setup_coding(), 1)
                self.assertIn('bubblewrap', output.getvalue())
                self.assertIn('bash setup.sh --skip-coding', output.getvalue())
                if external:
                    self.assertIn('coder model separately', output.getvalue())
                self.assertFalse(workspace.exists())

    def test_coding_setup_requires_agent_and_chat(self):
        plat = coding.current()
        self.enterContext(patch.object(paths, 'WORKSPACE', str(self.root)))
        self.enterContext(patch.object(hardware, 'coder_model', return_value='ollama/coder:1'))
        self.enterContext(patch.object(linux.linux_sandbox, 'bwrap', return_value='/usr/bin/bwrap'))
        self.enterContext(patch.multiple(coding, online=lambda *a: True, which=lambda name: name,
                                         run=lambda *a: self.fail('unexpected install')))
        self.enterContext(patch.multiple(plat, install_opencode=lambda: True, sandboxed=lambda *a: ['sandbox']))
        for failure in ('profile', 'exit', 'answer', 'chat', 'check', None):
            with self.subTest(failure=failure):
                self.output.seek(0)
                self.output.truncate()
                replies = [(0, 'version'), (0, 'coder:1'), (0, 'READY'),
                           (int(failure == 'exit'), 'error' if failure == 'answer' else 'READY')]
                with patch.object(coding, 'capture', side_effect=replies), \
                     patch.object(plat, 'make_sandbox_profile', return_value=failure != 'profile'), \
                     patch.object(services, 'start', return_value=int(failure == 'chat')), \
                     patch.object(plat, 'sandbox_check', return_value=int(failure == 'check')):
                    self.assertEqual(coding.setup_coding(), int(failure is not None))
                self.assertEqual('Start coding with' in self.output.getvalue(), failure is None)

    def test_full_setup_without_coding(self):
        components.save({'coding': False, 'desktop': False})
        for cmd, rc in itertools.product(('install', 'full-setup'), (0, 1)):
            with self.subTest(cmd=cmd, rc=rc):
                events = []
                with patch.multiple(setup, online=lambda *a: True, setup=lambda skip_coding: int(not skip_coding),
                                    spawn=lambda argv, log: events.append(argv[-1])), \
                     patch.object(setup.documents, 'get_documents', lambda: events.append('docs')), \
                     patch.object(coding, 'setup_coding', side_effect=AssertionError('coding')), \
                     patch.object(linux.Linux, 'start_ollama', lambda s: None), \
                     patch.object(hardware, 'auto_choose', lambda: None), \
                     patch.multiple(paths, WEBUI_DATA=str(self.root), WEBUI_STATIC=str(self.root)), \
                     patch.multiple(services, online=lambda: False, start_library=lambda: None, \
                                    start_chat=lambda online: events.append('start') or not rc, \
                                    write_workspace_shell=lambda: None, \
                                    run=lambda argv, **kw: events.append(Path(argv[1]).name) or 0), \
                     patch.multiple(library, downloading=lambda: False, download=lambda reload: events.append('library')):
                    self.assertEqual(cli.main([cmd]), rc)
                expected = ['docs', 'start']
                if not rc:
                    expected.extend(['configure-webui.py', 'sync' if cmd == 'install' else 'library'])
                self.assertEqual(events, expected)

    def test_setup_skip(self):
        components.save({'coding': False, 'desktop': False})
        with patch.multiple(linux.Linux, install_prerequisites=lambda s: True, configure_ollama=lambda s, x: None,
                            restart_ollama=lambda s: None, build_tray_app=lambda s: self.fail('tray')), \
             patch.multiple(setup, wait=lambda *a, **k: None, pull_models=lambda: None,
                            capture=lambda *a, **k: (0, ''), which=lambda n: None), \
             patch.object(coding, 'setup_coding', side_effect=AssertionError('coding')):
            self.assertEqual(cli.main(['setup']), 0)
            self.assertEqual(cli.main(['setup', '--skip-coding']), 0)
            os.environ['LOCALLLM_SKIP_CODING'] = '1'
            self.assertEqual(cli.main(['setup']), 0)

    def test_custom_state_registration(self):
        apps = self.root / 'apps'
        auto = self.root / 'auto/tray.desktop'
        units = self.root / 'units'
        commands = []

        def capture(cmd):
            commands.append(cmd)
            return 0, ''

        self.enterContext(patch.multiple(linux, APPS=str(apps), AUTOSTART=str(auto), capture=capture,
                                         USER_UNITS=str(units), SERVICE=units / 'sync.service',
                                         TIMER=units / 'sync.timer'))
        platform = linux.Linux()
        components.save({})
        with self.subTest('desktop'):
            self.assertTrue(platform.build_tray_app())
            self.assertFalse(apps.exists() or auto.parent.exists())
            self.assertIn('cannot inherit LOCALLLM_STATE', self.output.getvalue())
        with self.subTest('monthly'):
            with self.assertRaisesRegex(linux.ollama.ExternalError, 'cannot inherit LOCALLLM_STATE'):
                platform.schedule_monthly()
            self.assertFalse(units.exists())
        self.assertEqual(commands, [])

        (self.root / 'components.json').unlink()
        self.assertTrue(platform.build_tray_app())
        self.assertTrue(auto.is_file())
        self.assertTrue(platform.schedule_monthly())
        self.assertTrue(linux.TIMER.is_file())

    def test_desktop_off(self):
        apps = self.root / 'apps'
        auto = self.root / 'auto/tray.desktop'
        for agent, terminal, desktop in itertools.product((False, True), repeat=3):
            with self.subTest(agent=agent, terminal=terminal, desktop=desktop):
                components.save({'coding': agent, 'terminal': terminal, 'desktop': desktop})
                packages, sandbox, urls = [], [], []

                def probe(cmd):
                    if cmd[0] == 'dpkg':
                        packages.append(cmd[-1])
                    return 0, ''

                with patch.multiple(linux, APPS=str(apps), AUTOSTART=str(auto), capture=probe, which=lambda n: n), \
                     patch.multiple(linux.Linux, kiwix_serve=lambda s: 'kiwix', _gpu_advice=lambda s: None,
                                    _ensure_bwrap=lambda s: sandbox.append(True), open_url=lambda s, u: urls.append(u)), \
                     patch.multiple(services, online=lambda: False, start_library=lambda: None,
                                    start_chat=lambda online: True, write_workspace_shell=lambda: None,
                                    run=lambda *a, **k: 0), patch.object(linux.Linux, 'start_ollama', lambda s: None), \
                     patch.object(hardware, 'auto_choose', lambda: None), patch.object(paths, 'ensure_dirs'):
                    self.assertTrue(linux.Linux().install_prerequisites())
                    self.assertEqual('bubblewrap' in packages, agent or terminal)
                    self.assertEqual(bool(sandbox), agent or terminal)
                    for package in ('python3-gi', 'gir1.2-ayatanaappindicator3-0.1', 'zenity', 'libnotify-bin'):
                        self.assertEqual(package in packages, desktop)
                    with patch.object(paths, 'ROOT', paths.STATE):
                        self.assertTrue(linux.Linux().build_tray_app())
                    self.assertEqual(auto.exists(), desktop)
                    self.assertEqual(apps.exists(), desktop)
                    if desktop:
                        shutil.rmtree(apps)
                        auto.unlink()
                    self.assertEqual(services.start(), 0)
                    self.assertEqual(urls, [services.CHAT_URL] if desktop else [])

    def test_tray_before_gui(self):
        components.save({'desktop': False})
        result = subprocess.run([sys.executable, '-BS', 'menubar/linux_tray.py'], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_shell_policy_before_bootstrap(self):
        for name in ('core', 'bin'):
            (self.root / name).mkdir()
        for src in ('panel.sh', 'core/bootstrap.sh', 'core/run.sh'):
            shutil.copy(src, self.root / src)
        for src in Path('core').glob('*.py'):
            shutil.copy(src, self.root / src)
        for name in ('open', 'xdg-open', 'uv', 'curl'):
            program = self.root / 'bin' / name
            program.write_text(f'#!/bin/sh\necho {name}\n')
            program.chmod(0o700)
        os.environ['PATH'] = os.defpath
        components.save({'desktop': False})
        panel = subprocess.run(['/bin/bash', 'panel.sh'], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(panel.returncode, 0, panel.stderr)
        self.assertEqual(panel.stdout.strip(), 'curl')
        (self.root / 'components.json').write_text('{')
        for args in (['panel.sh'], ['core/run.sh', 'setup']):
            result = subprocess.run(['/bin/bash', *args], cwd=self.root, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('components.json', result.stderr)
            self.assertEqual(result.stdout, '')

    def test_default_and_non_linux(self):
        for platform in ('linux', 'darwin'):
            if platform == 'darwin':
                components.save({'coding': False, 'desktop': False})
            with patch.object(sys, 'platform', platform):
                self.assertEqual(set(hardware.plan()['roles']), {'main', 'embed', 'coder', 'autocomplete'})
                with patch.object(coding, 'setup_coding', return_value=0), \
                     patch.object(services, 'start', side_effect=AssertionError('unexpected start')):
                    self.assertEqual(setup.setup_tools_or_chat(), 0)

    def test_invalid_state(self):
        (self.root / 'components.json').write_text('{')
        with patch.object(paths, 'ensure_dirs', side_effect=AssertionError('directories')), \
             patch.object(services, 'stop', return_value=0):
            self.assertEqual(cli.main(['stop']), 0)
            for cmd in ('install', 'setup', 'start', 'full-setup'):
                with self.subTest(cmd=cmd):
                    self.assertEqual(cli.main([cmd]), 1)
                    self.assertIn('components.json', self.output.getvalue())
