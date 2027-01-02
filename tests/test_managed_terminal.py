"""Local machine policy and credential boundaries without a running WebUI."""
import asyncio
import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

from core import managed_terminal, paths, terminal_state
from core.components import ComponentError


class ManagedTerminalTests(unittest.TestCase):
    def setUp(self):
        self.policy = managed_terminal
        self.mid = 'm_1234abcd'
        self.workspace = str(Path(paths.WORKSPACE).resolve())
        self.row = managed_terminal._entry(self.mid, self.workspace)

    def select(self, rows, recorded=None, disabled=False, enabled=True):
        return self.policy._select(rows, self.workspace, recorded, disabled, enabled)

    def test_new_row_is_inert_and_admin_only(self):
        self.assertEqual(self.select([]), ('create', None))
        self.assertEqual(self.select([], enabled=False), ('off', None))
        self.assertIs(self.row['enabled'], False)
        self.assertIs(self.row['local']['localllm'], True)
        self.assertEqual(self.row['key'], '')
        self.assertEqual(self.row['config']['access_grants'], [])
        self.assertEqual(self.row['local']['root'], str(terminal_state.machine_root(self.mid)))

    def test_only_packager_disable_is_reversible(self):
        rows = [self.row]
        self.assertEqual(self.select(rows, self.mid), ('off', self.row))
        self.assertEqual(self.select(rows, self.mid, True), ('start', self.row))
        self.row['enabled'] = True
        self.assertEqual(self.select(rows, self.mid, enabled=False), ('disable', self.row))
        self.assertEqual(self.select(rows, self.mid), ('start', self.row))

    def test_admin_disable_during_shutdown_prevents_restart(self):
        with tempfile.TemporaryDirectory(dir=paths.ROOT) as directory:
            previous = paths.STATE
            paths.STATE = directory
            try:
                terminal_state.remember(self.mid, False)
                machine = Path(directory, 'machine.json')
                self.row['local']['status'] = 'ready'
                machine.write_text(json.dumps(dict(self.row, enabled=True)))

                async def connections():
                    return [json.loads(machine.read_text())]

                async def reconcile():
                    stopped = asyncio.Event()

                    def disable():
                        machine.write_text(json.dumps(self.row))
                        stopped.set()

                    asyncio.get_running_loop().call_soon(disable)
                    return await self.policy._select_after_stop(stopped.wait, connections, self.workspace)

                action, row, _ = asyncio.run(reconcile())
                self.assertEqual((action, row), ('off', self.row))
            finally:
                paths.STATE = previous

    def test_interrupted_provenance_write_cannot_reverse_admin_disable(self):
        self.row['local']['status'] = 'ready'
        self.assertEqual(self.select([self.row], self.mid, True), ('off', self.row))

    def test_activation_requires_unchanged_disable_provenance_and_component(self):
        allowed = self.policy._can_activate
        self.assertTrue(allowed(self.row, [self.row], self.workspace, (self.mid, True), True))
        for record in ((None, False), (self.mid, False)):
            self.assertFalse(allowed(self.row, [self.row], self.workspace, record, True))
        self.assertFalse(allowed(self.row, [self.row], self.workspace, (self.mid, True), False))
        edited = dict(self.row, name='Renamed')
        self.assertFalse(allowed(self.row, [edited], self.workspace, (self.mid, True), True))

    def test_failed_ready_save_preserves_retry_without_overriding_later_admin_disable(self):
        with tempfile.TemporaryDirectory(dir=paths.ROOT) as directory:
            previous = paths.STATE
            paths.STATE = directory
            try:
                terminal_state.remember(self.mid, True)
                machine = Path(directory, 'machine.json')
                machine.write_text(json.dumps(self.row))
                staging = Path(directory, 'staging', 'machine.json')

                async def save(row):
                    staging.write_text(json.dumps(row))
                    staging.replace(machine)

                with self.assertRaises(FileNotFoundError):
                    asyncio.run(self.policy._save_ready(self.row, '1.0', save))
                pending = json.loads(machine.read_text())
                self.assertEqual(self.select([pending], *terminal_state.record()), ('start', pending))

                staging.parent.mkdir()
                asyncio.run(self.policy._save_ready(pending, '1.0', save))
                ready = json.loads(machine.read_text())
                self.assertIs(ready['enabled'], True)
                self.assertEqual(ready['local']['status'], 'ready')
                ready['enabled'] = False
                self.assertEqual(self.select([ready], *terminal_state.record()), ('off', ready))
            finally:
                paths.STATE = previous

    def test_distinct_machines_claiming_one_workspace_are_ambiguous(self):
        other = self.policy._entry('m_87654321', self.workspace)
        with self.assertRaises(ComponentError):
            self.select([self.row, other], self.mid, True)

    def test_legacy_and_unrelated_are_not_adopted(self):
        remote = {'id': 'other', 'url': 'https://example.invalid'}
        self.assertEqual(self.select([remote]), ('create', None))
        del self.row['local']['localllm']
        for choice in (True, False):
            self.assertEqual(self.select([remote, self.row], enabled=choice), ('legacy', None))

    def test_conflicts_cannot_create_or_reenable(self):
        with self.assertRaises(ComponentError):
            self.select([], self.mid)
        with self.assertRaises(ComponentError):
            self.select([self.row, self.row])
        for changes in ({'localllm': 1}, {'start_dir': '/elsewhere'}, {'flags': '--debug'}):
            bad = dict(self.row, local={**self.row['local'], **changes})
            with self.assertRaises(ComponentError):
                self.select([bad])
        with self.assertRaises(ComponentError):
            self.select([dict(self.row, key='unexpected')], self.mid, True)

    def test_socket_cannot_be_replaced_or_redirected(self):
        with tempfile.TemporaryDirectory(dir=paths.ROOT) as directory:
            path = Path(directory, 'api.sock')
            with socket.socket(socket.AF_UNIX) as original, socket.socket(socket.AF_UNIX) as other:
                original.bind(str(path))
                identity = self.policy._socket_identity(path)
                path.unlink()
                other.bind(str(path))
                self.assertNotEqual(self.policy._socket_identity(path), identity)
                link = path.with_name('alias')
                link.symlink_to(path)
                with self.assertRaises(ComponentError):
                    self.policy._socket_identity(link)

    def test_socket_alone_is_not_proof_of_a_live_child(self):
        with tempfile.TemporaryDirectory(dir=paths.ROOT) as directory:
            path = Path(directory, 'api.sock')
            with socket.socket(socket.AF_UNIX) as sock, subprocess.Popen(['/bin/true']) as child:
                sock.bind(str(path))
                identity = self.policy._socket_identity(path)
                child.wait()
                for process in (None, child):
                    with self.assertRaises(ComponentError):
                        self.policy._verify_socket(path, identity, process)

    def test_other_machine_cannot_alias_the_credential_destination(self):
        alias = {'id': 'other', 'url': 'ssh://' + self.mid}
        with self.assertRaises(ComponentError):
            self.select([self.row, alias], self.mid, True)

    def test_websocket_uses_key_only_on_owned_connection_copy(self):
        row = dict(self.row, enabled=True)
        outbound = self.policy._socket_connection(row, self.mid, b'example')
        self.assertEqual(outbound['key'], 'example')
        self.assertEqual(row['key'], '')
        for invalid in (dict(row, enabled=False), dict(row, url='https://example.org'),
                        dict(row, local={}), dict(row, id='other')):
            with self.assertRaises(ComponentError):
                self.policy._socket_connection(invalid, self.mid, b'example')

    def test_authorization_is_private_to_outbound_headers(self):
        headers = {'authorization': 'browser', 'X-Chat-Id': 'chat'}
        outbound = self.policy._headers(headers, b'example')
        self.assertEqual(outbound, {'Authorization': 'Bearer example', 'X-Chat-Id': 'chat'})
        self.assertEqual(headers, {'authorization': 'browser', 'X-Chat-Id': 'chat'})
