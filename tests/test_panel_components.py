import http.client
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from core import components, paths
from core.platform import linux
from panel import server


OFF = dict(coding=False, terminal=False, desktop=False)


@unittest.skipUnless(sys.platform.startswith('linux'), 'Ubuntu panel')
class PanelComponents(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        for obj, name, value in [(paths, 'STATE', tmp.name), (server, 'JOBS', [])]:
            change = patch.object(obj, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.auto = self.state / 'tray.desktop'
        self.logs = self.state / 'logs'
        self.enterContext(patch.object(linux, 'AUTOSTART', str(self.auto)))
        self.enterContext(patch.object(paths, 'LOGS', str(self.logs)))
        self.enterContext(patch.object(server, 'PATH', tmp.name))
        self.http = server.Server(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=self.http.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.http.shutdown)

    def request(self, body=None, path='/api/components', token=True):
        conn = http.client.HTTPConnection(*self.http.server_address, timeout=3)
        headers = {'Host': f'localhost:{server.PORT}', 'Content-Type': 'application/json'}
        if token:
            headers['X-Token'] = server.TOKEN
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body)
        try:
            conn.request('GET' if body is None else 'POST', path, body, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_panel_roundtrip(self):
        code, first = self.request()
        self.assertEqual(code, 200)
        self.assertEqual({k: v['requested'] for k, v in first.items()},
                         dict(coding=True, terminal=True, desktop=True))
        self.assertFalse(list(self.state.iterdir()))
        for flags in itertools.product((False, True), repeat=3):
            choices = dict(zip(OFF, flags))
            code, saved = self.request(choices)
            self.assertEqual(code, 200)
            self.assertEqual(self.request(), (200, saved))
            self.assertEqual({k: v['requested'] for k, v in saved.items()}, choices)
            self.assertEqual(components.load(), choices)
        self.assertEqual(server.JOBS, [])

    def test_rejected_writes_preserve_choices(self):
        components.save(OFF)
        for body in [None, dict(OFF, coding=True)]:
            self.assertEqual(self.request(body, token=False)[0], 403)
        for body in [[], {'coding': True}, dict(OFF, extra=True), dict(OFF, coding=1),
                     b'{', b'{"coding":false,"coding":true,"terminal":false,"desktop":false}']:
            self.assertEqual(self.request(body)[0], 400)
            self.assertEqual(components.load(), OFF)
        server.JOBS.append(server.Job('everything', 'Setup', []))
        self.assertEqual(self.request(dict(OFF, coding=True))[0], 409)
        self.assertEqual(components.load(), OFF)

    def test_stale_actions_refused(self):
        components.save(OFF)
        # Keep a regression from spawning external processes during this test.
        with patch.object(server.Job, 'run', return_value=None), patch.object(server, 'open_coding_agent'):
            self.assertEqual(self.request({'action': 'coding'}, '/api/run')[0], 403)
            self.assertEqual(self.request({}, '/api/folders/code')[0], 403)
            self.assertEqual(server.JOBS, [])
            self.assertEqual(self.request({'action': 'offline_terminal'}, '/api/run')[0], 200)

    def test_restore_sandbox_prerequisites(self):
        code, result = self.request(dict(OFF, coding=True, terminal=True))
        self.assertEqual(code, 200)
        for key in ('coding', 'terminal'):
            self.assertIn('Apps and AI models', result[key]['next_action'])
        self.assertIn('configured coder', result['coding']['next_action'])

    def test_pending_is_not_applied(self):
        code, result = self.request(dict(OFF, terminal=True, desktop=True))
        self.assertEqual(code, 200)
        self.assertEqual(result['desktop']['observed'], 'autostart file absent')
        self.assertEqual(result['terminal']['observed'], 'unknown')
        for key in ('desktop', 'terminal'):
            self.assertTrue(result[key]['next_action'])
        self.assertEqual(result['coding']['observed'], 'blocked')
        self.assertIn('autostart', result['desktop']['next_action'].lower())
        self.assertIn('LOCALLLM_STATE', result['desktop']['next_action'])

    def test_local_evidence_is_not_readiness(self):
        self.assertEqual(self.request()[1]['coding']['observed'], 'OpenCode executable not found')
        exe = self.state / 'opencode'
        exe.touch(mode=0o700)
        self.auto.touch()
        result = self.request()[1]
        self.assertEqual(result['coding']['observed'], 'OpenCode executable found')
        self.assertEqual(result['desktop']['observed'], 'autostart file present')

    def test_terminal_history_is_not_current(self):
        self.logs.mkdir()
        record = self.logs / 'terminal-check'
        record.write_bytes(b'on:absent')
        result = self.request(OFF)[1]['terminal']
        self.assertEqual(result['observed'], 'absent (pending) at last recorded check; choice now different')
        self.assertEqual(self.request(dict(OFF, terminal=True))[1]['terminal']['observed'],
                         'absent (pending) at last recorded check')
        for state in (b'on', b'off'):
            record.write_bytes(state + b':pending')
            self.assertEqual(self.request(dict(OFF, terminal=state == b'on'))[1]['terminal']['observed'],
                             'pending at last recorded check')
        self.request(dict(OFF, terminal=True))
        record.write_bytes(b'on:verified sandbox')
        self.assertEqual(self.request()[1]['terminal']['observed'],
                         'verified sandbox at last recorded check')
        record.write_bytes(b'on:disabled')
        self.assertEqual(self.request()[1]['terminal']['observed'],
                         'disabled (pending) at last recorded check')
        record.write_bytes(b'on:verified sandbox\xffprivate')
        result = self.request()[1]
        self.assertEqual(result['terminal']['observed'], 'unknown')
        self.assertNotIn('private', str(result))

    def test_relative_state_child(self):
        # Run the panel from outside the repo; the terminal starts in a different directory.
        script = '''
import os, shlex, subprocess, sys
from panel import server
from core import components, paths
from unittest.mock import patch
components.save(dict(coding=False))
probe = [sys.executable, '-B', '-c', 'from core import components; assert not components.load()["coding"]']
job = server.Job('probe', 'probe', probe)
subprocess.run(probe, cwd=server.HERE, env=job.env, check=True)
server.HERE = os.getcwd()
with open('code.sh', 'w') as out:
    out.write(shlex.join(probe))
lines = []
with patch.object(server, 'platform') as platform:
    platform.return_value.open_terminal.side_effect = lambda commands, title: lines.extend(commands)
    server.open_coding_agent(paths.WORKSPACE)
assert lines
command = '\\n'.join(lines)
subprocess.run(['bash', '-c', command], cwd=paths.STATE, check=True)
'''
        env = dict(os.environ, LOCALLLM_STATE='relative state', PYTHONPATH=server.HERE)
        subprocess.run([sys.executable, '-B', '-c', script], cwd=self.state, env=env, check=True)
