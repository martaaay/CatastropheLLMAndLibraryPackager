import contextlib
import copy
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from core import components, paths
from core.platform.linux import Linux


class TerminalClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('configure', Path(paths.ROOT, 'configure-webui.py'))
        cls.web = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.web)

    def test_native_request_is_authenticated_and_bodyless(self):
        request = self.web.terminal_request('session', 'linux', False)
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.selector, '/api/v1/localllm/terminal')
        self.assertEqual(request.get_header('Authorization'), 'Bearer session')
        self.assertIsNone(request.data)
        for system, compose in [('darwin', False), ('linux', True), ('linux', False)]:
            token = '' if system == 'linux' and not compose else 'session'
            self.assertIsNone(self.web.terminal_request(token, system, compose))

    def test_current_start_controls_download_permission(self):
        for online in (False, True, False):
            request = self.web.terminal_request('session', 'linux', False, online)
            expected = '/api/v1/localllm/terminal' + ('?online=true' if online else '')
            self.assertEqual(request.selector, expected)

    def test_only_matching_verified_states_are_successful(self):
        for enabled, state, expected in [
                (True, 'ready', 'verified sandbox'), (False, 'off', 'disabled'),
                (False, 'ready', 'pending'), (True, 'off', 'pending'),
                (True, 'pending', 'pending'), (False, 'pending', 'pending'),
                (True, 'failed', 'pending'), (True, [], 'pending')]:
            with self.subTest(enabled=enabled, state=state):
                self.assertEqual(self.web.terminal_outcome(enabled, 200, {'state': state}), expected)
        for code, data in [(200, None), (200, []), (200, {}), (500, {'state': 'ready'}),
                           (503, {'state': 'legacy'}), (404, None), (405, None)]:
            self.assertEqual(self.web.terminal_outcome(True, code, data), 'pending')

    def test_missing_route_allows_only_legacy_disable(self):
        for code in (404, 405):
            self.assertEqual(self.web.terminal_outcome(False, code, None), 'legacy')
        for code in (401, 403, 500):
            self.assertEqual(self.web.terminal_outcome(False, code, None), 'pending')
        for enabled in (True, False):
            self.assertEqual(self.web.terminal_outcome(enabled, 200, {'state': 'legacy'}), 'legacy')

    def test_managed_rows_are_not_legacy_launchers(self):
        self.assertTrue(self.web.managed_terminal([{'local': {'localllm': True}}]))
        for local in (None, {}, {'localllm': 1}, {'localllm': 'true'}):
            self.assertFalse(self.web.managed_terminal([{'local': local}]))


class TerminalProcessTests(unittest.TestCase):
    def test_unrelated_process_with_matching_arguments_survives(self):
        from core.terminal_state import stop_owned
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / 'bin/open-terminal'
            binary.parent.mkdir()
            binary.write_text('#!/bin/sh\nwhile :; do :; done\n')
            binary.chmod(0o700)
            with subprocess.Popen([binary, 'run']) as owned, \
                 subprocess.Popen(['other', binary, 'run'], executable='/usr/bin/yes',
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as other:
                try:
                    with patch.object(Path, 'iterdir', return_value=[Path('/proc', str(child.pid))
                                                                    for child in (owned, other)]):
                        stop_owned(root)
                    self.assertIsNotNone(owned.poll())
                    self.assertIsNone(other.poll())
                finally:
                    owned.kill()
                    other.kill()


class TerminalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.workspace = str(self.home / 'workspace')
        self.enterContext(patch.dict(os.environ, HOME=tmp.name, LOCALLLM_ONLINE='1'))
        self.enterContext(patch.multiple(paths, WORKSPACE=self.workspace, STATE=tmp.name,
                                         LOGS=str(self.home / 'logs'),
                                         SANDBOX_CONF=str(self.home / 'sandbox.conf'),
                                         ALLOWED_FOLDERS=str(self.home / 'folders')))
        spec = importlib.util.spec_from_file_location('configure', Path(paths.ROOT, 'configure-webui.py'))
        self.web = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.web)
        self.mid = 'm_0123abcd'
        self.root = self.home / '.open-webui' / self.mid
        self.root.mkdir(parents=True)
        self.start = self.root / 'start.sh'
        prefix = '#!/bin/sh\nOPEN_TERMINAL_API_KEY_FILE="$ROOT/key" '
        self.stock = prefix + 'nohup "$ROOT/bin/open-terminal" run &\n'
        self.enterContext(patch('core.terminal_state.STOCK_SHA256',
                                hashlib.sha256(self.stock.encode()).hexdigest(), create=True))
        self.script = prefix + Linux().terminal_launch()[0] + ' &\n'
        self.start.write_text(self.script)
        self.start.chmod(0o700)
        (self.root / 'start_dir').write_text(self.workspace)
        self.local = dict(name='This computer (sandboxed workspace)',
                          id=self.mid, url='local://' + self.mid, enabled=True,
                          local=dict(start_dir=self.workspace, root=str(self.root)))
        self.rows = [self.local]
        self.posts = []
        self.health = []
        self.denied = True
        self.web.req = self.request
        from core.terminal_state import stop_owned
        self.stop_owned = stop_owned
        self.enterContext(patch('core.terminal_state.stop_owned'))
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def request(self, method, path, body=None, token=None, **kwargs):
        self.assertEqual(token, 'session')
        if method == 'POST':
            self.posts.append(path)
        if path == '/api/v1/configs/machines':
            if method == 'POST':
                self.rows = copy.deepcopy(body['MACHINE_CONNECTIONS'])
            return 200, {'MACHINE_CONNECTIONS': copy.deepcopy(self.rows)}
        if path == f'/api/v1/machines/{self.mid}/health':
            self.health.append(self.rows[0]['enabled'])
            return (404 if self.denied and not self.rows[0]['enabled'] else 200), {}
        if path == '/api/v1/machines/local' and method == 'GET':
            return 200, {'added': bool(self.rows)}
        raise AssertionError(path)

    def test_ownership_not_display_name(self):
        from core.terminal_state import owned_machine
        foreign = dict(name='This computer (sandboxed workspace)', id='remote', url='https://example.org')
        self.assertIsNone(owned_machine([foreign], self.workspace, None))
        self.assertEqual(owned_machine([self.local], self.workspace, None), self.mid)
        for rows in ([foreign | dict(id=self.mid)], [self.local, self.local],
                     [self.local | dict(local=dict(root=str(self.root), start_dir='/other'))],
                     [self.local | dict(id='../escape')]):
            with self.assertRaises(components.ComponentError):
                owned_machine(rows, self.workspace, self.mid)
        self.start.rename(self.home / 'other')
        self.start.symlink_to(self.home / 'other')
        self.assertFalse(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.posts)

    def test_terminal_check_records_only_verified_facts(self):
        record = Path(paths.LOGS, 'terminal-check')
        self.rows = []
        self.web.finish_terminal('session', False, 'legacy')
        self.assertEqual(record.read_bytes(), b'off:absent')
        self.web.finish_terminal('session', True, 'legacy')
        self.assertEqual(record.read_bytes(), b'on:absent')
        self.assertFalse(self.posts)
        self.rows = [self.local]
        self.web.finish_terminal('session', False, 'legacy')
        self.assertEqual(record.read_bytes(), b'off:disabled')
        with patch.object(Linux, 'sandbox_check', return_value=(0, '')):
            self.web.finish_terminal('session', True, 'legacy')
        self.assertEqual(record.read_bytes(), b'on:verified sandbox')
        self.denied = False
        self.web.finish_terminal('session', False, 'legacy')
        self.assertEqual(record.read_bytes(), b'off:unknown')

    def test_managed_machine_without_launcher_is_not_adopted(self):
        self.start.unlink()
        self.local['local']['localllm'] = True
        self.assertEqual(self.web.observe_terminal('session'), 'pending')
        self.assertFalse(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.posts)
        self.assertFalse(self.health)

    def test_disabled_fresh_does_not_install(self):
        self.rows = []
        self.assertTrue(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.posts)
        self.assertFalse(Path(self.workspace).exists())

    def test_disable_verify_repeat_restore(self):
        self.rows.append(self.remote_machine() | dict(
            id='m_76543210', url='local://m_76543210',
            local=dict(root='/other', start_dir='/other')))
        before = copy.deepcopy(self.rows)
        self.assertTrue(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.rows[0]['enabled'])
        self.assertTrue(self.web.reconcile_terminal('session', False))
        self.assertEqual(len(self.posts), 1)
        state = self.home / 'terminal-state.json'
        self.assertEqual(state.stat().st_mode & 0o777, 0o600)
        self.assertNotIn('/other', state.read_text())
        with patch.object(Linux, 'sandbox_check', return_value=(0, '')):
            self.assertTrue(self.web.reconcile_terminal('session', True))
        self.assertEqual(self.rows, before)

    def test_reenable_requires_sandbox(self):
        self.start.write_text(self.web.TERMINAL_REFUSE)
        self.assertTrue(self.web.reconcile_terminal('session', False))
        with patch.object(Linux, 'sandbox_check', return_value=(1, '')):
            self.assertFalse(self.web.reconcile_terminal('session', True))
        self.assertFalse(self.rows[0]['enabled'])
        self.assertEqual(len(self.posts), 1)

    def test_foreign_alias_of_owned_root_is_ambiguous(self):
        self.rows.append(dict(id='m_76543210', url='local://m_76543210', enabled=True,
                              local=dict(root=str(self.root), start_dir='/other')))
        self.assertFalse(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.posts)

    def test_administrator_disabled(self):
        self.local['enabled'] = False
        self.assertTrue(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.web.reconcile_terminal('session', True))
        self.assertFalse(self.posts)

    def test_interrupted_disable(self):
        self.denied = False
        self.assertFalse(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.web.reconcile_terminal('session', True))
        self.assertFalse(self.rows[0]['enabled'])

    def remote_machine(self):
        return dict(id='remote', name='Manual', enabled=False, url='https://example.org',
                    path='/openapi.json', key='', auth_type='bearer', forward_cookies=False,
                    config=None, server_type=None, extension={'options': [1, False]})

    def test_disable_preserves_normalized_http_machine_and_accepts_target_defaults(self):
        remote = self.remote_machine()
        self.rows.append(copy.deepcopy(remote))

        def normalize(method, *args, **kwargs):
            response = self.request(method, *args, **kwargs)
            if method == 'POST':
                self.rows[0].update(path='/openapi.json', key='', auth_type='bearer',
                                    forward_cookies=False, config=None, server_type=None)
            return response

        self.web.req = normalize
        self.assertTrue(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.rows[0]['enabled'])
        self.assertEqual(self.rows[1], remote)

    def test_lossy_machine_refused_before_post(self):
        for change in ({'policy': {}}, {'lifecycle': None}, {'enabled': 0},
                       {'forward_cookies': 'false'}, {'url': None}, {}):
            remote = self.remote_machine() | change
            if not change:
                del remote['key']
            with self.subTest(change=change):
                self.rows = [self.local, remote]
                with self.assertRaises(components.ComponentError):
                    self.web.update_machine('session', self.rows, self.mid, False)
                self.assertFalse(self.posts)

    def test_machine_reread_rejects_unexpected_changes(self):
        def changed(method, *args, **kwargs):
            response = self.request(method, *args, **kwargs)
            if method == 'POST':
                self.rows[index].update(change)
            return response

        self.web.req = changed
        for index, change in ((0, {'name': 'unexpected'}), (0, {'extra': None}),
                              (0, {'enabled': 0}), (0, {'local': {}}),
                              (1, {'extension': {'options': [1, 0]}})):
            with self.subTest(index=index, change=change):
                self.rows = [self.local, self.remote_machine()]
                self.posts.clear()
                with self.assertRaises(components.ComponentError):
                    self.web.update_machine('session', self.rows, self.mid, False)
                self.assertEqual(self.posts, [self.web.MACHINES])

    def test_conflict_or_lossy_update(self):
        def changing(*args, **kwargs):
            response = self.request(*args, **kwargs)
            self.rows[0]['name'] = 'changed'
            return response
        self.web.req = changing
        self.assertFalse(self.web.reconcile_terminal('session', False))
        self.web.req = self.request
        self.rows.append(dict(id='remote', url='https://example.org', policy={'restricted': True}))
        self.assertFalse(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.posts)

    def test_observation_never_probes_active(self):
        self.assertEqual(self.web.observe_terminal('session'), 'unknown')
        self.local['enabled'] = False
        self.assertEqual(self.web.observe_terminal('session'), 'disabled')
        self.denied = False
        self.assertEqual(self.web.observe_terminal('session'), 'unknown')
        self.assertFalse(self.posts)

    def test_online_opt_in_does_not_provision(self):
        self.rows = []
        self.assertFalse(self.web.reconcile_terminal('session', True))
        self.assertFalse(self.posts)
        self.assertFalse(Path(self.workspace).exists())
        self.assertIn('pending', self.log.getvalue())

    def test_only_complete_sandbox_launcher_without_flags(self):
        for body in (self.stock, '#!/bin/sh\n' + Linux().terminal_launch()[0] + ' &\necho extra\n',
                     self.script + 'echo extra\n', self.script.replace('FILE=', 'BAD='),
                     self.script.replace('\n', '\r\n')):
            self.start.write_bytes(body.encode())
            self.assertFalse(self.web.reconcile_terminal('session', False))
        self.start.write_text(self.script)
        (self.root / 'flags').write_text('--extra')
        self.assertFalse(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.posts)

    def test_active_failure_disables_and_can_retry(self):
        during = []
        def check(*args, **kwargs):
            during.append((self.rows[0]['enabled'], self.start.read_text()))
            return 1, ''
        with patch.object(Linux, 'sandbox_check', check):
            self.assertFalse(self.web.reconcile_terminal('session', True))
        self.assertEqual(during, [(False, self.script)])
        self.assertFalse(self.rows[0]['enabled'])
        self.assertEqual(self.start.read_text(), self.script)
        with patch.object(Linux, 'sandbox_check', return_value=(0, '')):
            self.assertTrue(self.web.reconcile_terminal('session', True))
        self.assertTrue(self.rows[0]['enabled'])

    def test_unchanged_profile_keeps_active_session(self):
        with patch.object(Linux, 'sandbox_check', return_value=(0, '')):
            self.assertTrue(self.web.reconcile_terminal('session', True))
            self.posts.clear()
            with self.running_terminal() as child:
                self.assertTrue(self.web.reconcile_terminal('session', True))
                self.assertIsNone(child.poll())
                self.assertFalse(self.posts)
                self.assertTrue(self.web.reconcile_terminal('session', False))
                self.assertIsNotNone(child.poll())

    @contextlib.contextmanager
    def running_terminal(self):
        binary = self.root / 'bin/open-terminal'
        binary.parent.mkdir(exist_ok=True)
        binary.write_text('#!/bin/sh\nwhile :; do :; done\n')
        binary.chmod(0o700)
        with subprocess.Popen([binary, 'run']) as child:
            try:
                with patch('core.terminal_state.stop_owned', self.stop_owned), \
                     patch.object(Path, 'iterdir', return_value=[Path('/proc', str(child.pid))]):
                    yield child
            finally:
                child.kill()


    def test_active_verified_adoption_write_error_does_not_interrupt_access(self):
        with patch.object(Linux, 'sandbox_check', return_value=(0, '')):
            self.assertTrue(self.web.reconcile_terminal('session', True))
            self.posts.clear()
            with patch.object(paths, 'STATE', str(self.home / 'missing')):
                self.assertFalse(self.web.reconcile_terminal('session', True))
            self.assertFalse(self.posts)
            self.assertTrue(self.rows[0]['enabled'])

    def test_renamed_machine_not_adopted(self):
        self.local['name'] = 'Personal'
        self.assertFalse(self.web.reconcile_terminal('session', False))
        self.assertFalse(self.posts)
        self.assertFalse((self.home / 'terminal-state.json').exists())

    def test_disable_state_write_failure_still_stops_and_checks_denial(self):
        with self.running_terminal() as child, patch.object(paths, 'STATE', str(self.home / 'missing')):
            self.assertFalse(self.web.reconcile_terminal('session', False))
            self.assertFalse(self.rows[0]['enabled'])
            self.assertIsNotNone(child.poll())
            self.assertEqual(self.health, [False])

    def test_rejected_disable_stops_without_probing_enabled_machine(self):
        def rejected(method, *args, **kwargs):
            if method == 'POST':
                return 503, {'detail': 'private payload'}
            return self.request(method, *args, **kwargs)
        self.web.req = rejected
        with self.running_terminal() as child:
            self.assertFalse(self.web.reconcile_terminal('session', False))
            self.assertIsNotNone(child.poll())
            self.assertTrue(self.rows[0]['enabled'])
            self.assertEqual(self.health, [])
            self.assertNotIn('private payload', self.log.getvalue())

    def test_lost_disable_response_does_not_probe_replacement(self):
        def replaced(method, *args, **kwargs):
            response = self.request(method, *args, **kwargs)
            if method == 'POST':
                self.rows[0]['local']['start_dir'] = '/other'
                raise OSError('private payload')
            return response
        self.web.req = replaced
        self.assertFalse(self.web.reconcile_terminal('session', False))
        self.assertEqual(self.health, [])
        self.assertNotIn('private payload', self.log.getvalue())

    def test_lost_disable_response_still_stops_and_checks_denial(self):
        def interrupted(method, *args, **kwargs):
            response = self.request(method, *args, **kwargs)
            if method == 'POST':
                raise OSError('private payload')
            return response
        self.web.req = interrupted
        with self.running_terminal() as child:
            self.assertFalse(self.web.reconcile_terminal('session', False))
            self.assertIsNotNone(child.poll())
            self.assertEqual(self.health, [False])
            self.assertNotIn('private payload', self.log.getvalue())

    def test_enable_failure_rechecks_identity_and_preserves_fresh_settings(self):
        for fault in ('profile', 'launcher', 'remote', 'normalized', 'lost', 'replacement', 'conflict'):
            with self.subTest(fault=fault), contextlib.ExitStack() as stack:
                self.web.req = self.request
                self.rows = [self.local, self.remote_machine()]
                self.start.write_text(self.script)
                self.assertTrue(self.web.reconcile_terminal('session', False))
                self.posts.clear()
                self.health.clear()
                self.log.truncate(0)
                self.log.seek(0)
                reads = []
                children = []
                def change(method, path, *args, **kwargs):
                    response = self.request(method, path, *args, **kwargs)
                    if method == 'POST' and self.rows[0]['enabled']:
                        children.append(stack.enter_context(self.running_terminal()))
                        if fault == 'lost':
                            raise OSError('lost response')
                        if fault == 'normalized':
                            self.rows[0]['path'] = '/openapi.json'
                        if fault in ('profile', 'normalized'):
                            (self.root / Linux().terminal_profile_name).write_bytes(b'changed')
                        elif fault == 'launcher':
                            self.start.write_text('unexpected')
                        elif fault == 'replacement':
                            self.rows[0]['local']['start_dir'] = '/other'
                        else:
                            self.rows[1]['name'] = 'Concurrent'
                    elif method == 'GET' and path == self.web.MACHINES and children:
                        reads.append(path)
                        if fault == 'conflict' and len(reads) == 2:
                            self.rows[1]['name'] = 'Later'
                    return response
                self.web.req = change
                with patch.object(Linux, 'sandbox_check', return_value=(0, '')):
                    self.assertFalse(self.web.reconcile_terminal('session', True))
                if fault in ('replacement', 'conflict'):
                    self.assertEqual(len(self.posts), 1)
                    self.assertIn('rollback', self.log.getvalue())
                else:
                    self.assertFalse(self.rows[0]['enabled'])
                    self.assertEqual(self.health, [False, False])
                if fault == 'remote':
                    self.assertEqual(self.rows[1]['name'], 'Concurrent')
                self.assertIsNotNone(children[0].poll())

    def test_restore_conflict_preserves_provenance(self):
        self.assertTrue(self.web.reconcile_terminal('session', False))
        def change(*args, **kwargs):
            self.rows[0]['name'] = 'changed'
            return 0, ''
        with patch.object(Linux, 'sandbox_check', change):
            self.assertFalse(self.web.reconcile_terminal('session', True))
        self.assertFalse(self.rows[0]['enabled'])
        with patch.object(Linux, 'sandbox_check', return_value=(0, '')):
            self.assertTrue(self.web.reconcile_terminal('session', True))

    def test_ambiguous_enable_cannot_reverse_later_admin_disable(self):
        self.assertTrue(self.web.reconcile_terminal('session', False))
        def interrupted(method, *args, **kwargs):
            response = self.request(method, *args, **kwargs)
            if method == 'POST':
                self.rows[0]['enabled'] = False  # Independent administrator disable.
                raise OSError('lost response')
            return response
        self.web.req = interrupted
        with patch.object(Linux, 'sandbox_check', return_value=(0, '')):
            self.assertFalse(self.web.reconcile_terminal('session', True))
            self.assertFalse(self.rows[0]['enabled'])
            self.web.req = self.request
            self.assertFalse(self.web.reconcile_terminal('session', True))
            self.assertFalse(self.rows[0]['enabled'])

    def test_changed_launcher_before_enable_is_not_posted(self):
        self.assertTrue(self.web.reconcile_terminal('session', False))
        reads = []
        def change(method, path, *args, **kwargs):
            if method == 'GET' and path == self.web.MACHINES:
                reads.append(path)
                if len(reads) == 2:
                    self.start.write_text(self.web.TERMINAL_REFUSE)
            return self.request(method, path, *args, **kwargs)
        self.web.req = change
        with patch.object(Linux, 'sandbox_check', return_value=(0, '')):
            self.assertFalse(self.web.reconcile_terminal('session', True))
        self.assertFalse(self.rows[0]['enabled'])

    def test_failed_restore_can_retry(self):
        self.assertTrue(self.web.reconcile_terminal('session', False))
        with patch.object(Linux, 'sandbox_check', return_value=(1, '')):
            self.assertFalse(self.web.reconcile_terminal('session', True))
        self.assertFalse(self.rows[0]['enabled'])
        with patch.object(Linux, 'sandbox_check', return_value=(0, '')):
            self.assertTrue(self.web.reconcile_terminal('session', True))

    def test_unavailable_redacted(self):
        def unavailable(*args, **kwargs):
            raise OSError('private payload')
        self.web.req = unavailable
        self.assertFalse(self.web.reconcile_terminal('session', False))
        self.assertNotIn('private payload', self.log.getvalue())
