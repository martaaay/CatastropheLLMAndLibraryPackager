from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
import warnings

from core import paths
from core.components import ComponentError


class TerminalRuntimeTests(unittest.TestCase):
    def setUp(self):
        from core import terminal_runtime
        self.runtime = terminal_runtime
        tmp = tempfile.TemporaryDirectory(dir=paths.ROOT, prefix='')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / '.open-webui/m_0123abcd'
        self.root.mkdir(mode=0o700, parents=True)

    def test_private_owned_machine_only(self):
        validate = self.runtime._validate_root
        validate(self.root, self.home)
        for bad in (self.root.relative_to(self.home), self.home, self.root.parent / 'other'):
            with self.assertRaises(ComponentError):
                validate(bad, self.home)
        self.root.chmod(0o755)
        with self.assertRaises(ComponentError):
            validate(self.root, self.home)
        self.root.chmod(0o700)
        (self.root / 'run').symlink_to(self.home)
        with self.assertRaises(ComponentError):
            validate(self.root, self.home)

    def test_offline_missing_install_does_not_create_anything(self):
        with self.assertRaises(ComponentError):
            self.runtime._installation(self.root, False)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_metadata_pin_and_launcher_containment(self):
        tool = self.root / 'tools/open-terminal'
        info = tool / 'lib/python3.12/site-packages/open_terminal-0.19.4.dist-info'
        info.mkdir(parents=True)
        launcher = self.root / 'bin/open-terminal'
        launcher.parent.mkdir()
        entry = tool / 'bin/open-terminal'
        entry.parent.mkdir()
        entry.touch(mode=0o700)
        launcher.symlink_to(entry)
        metadata = info / 'METADATA'
        metadata.write_text('Name: open-terminal\nVersion: 0.19.3\n')
        with self.assertRaises(ComponentError):
            self.runtime._installation(self.root, False)
        metadata.write_text('Name: open-terminal\nVersion: 0.19.4\n')
        python = tool / 'bin/python'
        with self.assertRaises(ComponentError):
            self.runtime._installation(self.root, False)
        python.symlink_to('/usr/bin/python3')
        with self.assertRaises(ComponentError):
            self.runtime._installation(self.root, False)
        python.unlink()
        managed = self.root / 'python/bin/python3.12'
        managed.parent.mkdir(parents=True)
        managed.touch(mode=0o600)
        python.symlink_to(managed)
        with self.assertRaises(ComponentError):
            self.runtime._installation(self.root, False)
        managed.chmod(0o722)
        with self.assertRaises(ComponentError):
            self.runtime._installation(self.root, False)
        managed.chmod(0o700)
        python.unlink()
        cached = self.root / 'cache/python'
        cached.parent.mkdir()
        cached.touch(mode=0o700)
        python.symlink_to(cached)
        with self.assertRaises(ComponentError):
            self.runtime._installation(self.root, False)
        python.unlink()
        python.symlink_to(managed)
        self.assertEqual(self.runtime._installation(self.root, False), '0.19.4')
        launcher.unlink()
        launcher.symlink_to('/bin/true')
        with self.assertRaises(ComponentError):
            self.runtime._installation(self.root, False)

    def test_preflight_restricts_mounts_without_reserving_install_root(self):
        args = self.runtime._profile(self.root, paths.WORKSPACE, ipc=False)
        self.assertNotIn('--bind-try', args)
        self.assertNotIn('--ro-bind-try', args)
        self.assertEqual([args[i+1] for i, arg in enumerate(args) if arg == '--bind'],
                         [paths.WORKSPACE])
        self.assertIn(str(self.root), [args[i+1] for i, arg in enumerate(args)
                                      if arg == '--ro-bind'])
        self.assertTrue(self.runtime._prepare_install(self.root, True))

    @unittest.skipUnless(Path('/proc/self/ns/net').exists(), 'Linux namespace checks')
    def test_probe_rejects_host_exposure_before_install(self):
        sentinel = self.home / "private ' file"
        sentinel.touch()
        env = self.runtime._environment()
        def check(reason, network='', software='', **extra):
            result = subprocess.run(
                ['/usr/bin/python3', '-I', '-c', self.runtime._PROBE,
                 self.root, self.home, sentinel, network, software, 'preflight'],
                env={**env, **extra}, cwd=self.home, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stderr.strip(), reason)
        check('Unexpected environment', UNRELATED='1')
        check('Host file visible')
        sentinel.unlink()
        check('Shared network', str(Path('/proc/self/ns/net').stat().st_ino))
        check('Writable software', software=self.home)
        check('Writable installation')
        self.assertEqual(list(self.home.iterdir()), [self.root.parent])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_only_workspace_and_ipc_are_writable_host_mounts(self):
        with warnings.catch_warnings(record=True) as observed:
            warnings.simplefilter('always', ResourceWarning)
            args = self.runtime._profile(self.root, paths.WORKSPACE)
        self.assertEqual([str(w.message) for w in observed], [])
        self.assertIn('--die-with-parent', args)
        self.assertIn('--unshare-all', args)
        self.assertNotIn('--bind-try', args)
        self.assertNotIn('--ro-bind-try', args)
        mounts = [args[i:i+3] for i, option in enumerate(args) if option in ('--bind', '--ro-bind')]
        root = str(self.root)
        self.assertIn(['--ro-bind', root, root], mounts)
        self.assertEqual([m for m in mounts if m[0] == '--bind'], [
            ['--bind', paths.WORKSPACE, paths.WORKSPACE],
            ['--bind', root + '/run', root + '/run']])
        with self.assertRaises(ComponentError):
            self.runtime._profile(self.root, root + '/tools')

    def test_ipc_command_bypasses_cli_and_passes_only_key_location(self):
        command = self.runtime._server_command(self.root)
        self.assertEqual(command, [
            self.root / 'tools/open-terminal/bin/python', '-I', '-c',
            'import sys; from open_terminal.ipc import run_server; run_server(sys.argv[1])',
            self.root / 'run/api.sock'])
        env = self.runtime._environment()
        with self.runtime._key_pipe(b'pipe-only-example') as reader:
            self.assertNotIn(reader.read().decode(), repr((command, env)))
        self.assertFalse(any(name.lower().endswith('_proxy') for name in env))

    def test_installer_routes_both_protocols_without_proxy_bypass(self):
        proxy = 'http://127.0.0.1:8080'
        for name in ('HTTP_PROXY', 'https_proxy'):
            env = self.runtime._installer_environment(self.root, {name: proxy, 'NO_PROXY': '*'})
            self.assertEqual(env['HTTP_PROXY'], proxy)
            self.assertEqual(env['HTTPS_PROXY'], proxy)
            self.assertNotIn('NO_PROXY', env)
        for bad in ('http://user@example.org', 'ftp://example.org', 'http://host:bad',
                    'http://host/path', 'http://host?token', 'http://'):
            with self.assertRaises(ComponentError):
                self.runtime._installer_environment(self.root, {'HTTPS_PROXY': bad})

    def test_only_marked_interrupted_install_can_retry_online(self):
        prepare = self.runtime._prepare_install
        self.assertTrue(prepare(self.root, True))
        (self.root / 'cache').mkdir()
        with self.assertRaises(ComponentError):
            prepare(self.root, False)
        self.assertTrue(prepare(self.root, True))
        (self.root / 'tools').symlink_to(self.home)
        with self.assertRaises(ComponentError):
            prepare(self.root, True)
        (self.root / 'tools').unlink()
        (self.root / 'tools').mkdir()
        (self.root / 'tools/open-terminal').symlink_to(self.home)
        with self.assertRaises(ComponentError):
            prepare(self.root, True)
        (self.root / '.installing').rmdir()
        self.assertFalse(prepare(self.root, True))

    def test_clean_environment_only_passes_key_location(self):
        env = self.runtime._environment()
        self.assertEqual(env['OPEN_TERMINAL_API_KEY_FILE'], '/proc/self/fd/0')
        self.assertEqual(env['PATH'], '/usr/bin:/bin')
        self.assertFalse({'OPEN_TERMINAL_API_KEY', 'PYTHONPATH', 'USER', 'PWD'} & env.keys())

    def test_pipe_transmits_exact_bytes_and_eof(self):
        with self.runtime._key_pipe(b'example') as reader:
            self.assertEqual(reader.read(), b'example')
        with self.assertRaises(ComponentError):
            self.runtime._key_pipe(b'bad\r\nheader')

    def test_exited_child_cannot_be_ready(self):
        with subprocess.Popen(['/bin/true']) as child:
            child.wait()
            with self.assertRaises(ComponentError):
                self.runtime._wait(child, self.root / 'run/api.sock', b'example')

    def test_reject_workspace_nested_installation(self):
        root = Path(paths.WORKSPACE) / '.open-webui/m_0123abcd'
        with self.assertRaises(ComponentError):
            self.runtime._profile(root, paths.WORKSPACE)

    def test_stale_socket_allows_rebind(self):
        path = self.home / 'api.sock'
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path))
            server.listen()
        self.runtime._prepare_socket(path)
        with socket.socket(socket.AF_UNIX) as replacement:
            replacement.bind(str(path))

    def test_live_socket_survives_restart_and_stop(self):
        path = self.home / 'run/api.sock'
        path.parent.mkdir(mode=0o700)
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path))
            server.listen()
            with self.assertRaises(ComponentError):
                self.runtime._prepare_socket(path)
            with subprocess.Popen(['/bin/true']) as child:
                child.wait()
                self.runtime._children[self.home] = child
                self.runtime.stop(self.home)
            self.assertTrue(path.is_socket())
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(str(path))

    def test_refuses_unsafe_or_ambiguous_socket_paths(self):
        path = self.home / 'api.sock'
        target = self.home / 'target'
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(target))
        path.symlink_to(target)
        with self.assertRaises(ComponentError):
            self.runtime._prepare_socket(path)
        self.assertTrue(path.is_symlink())
        self.assertTrue(target.is_socket())
        path.unlink()
        path.touch()
        with self.assertRaises(ComponentError):
            self.runtime._prepare_socket(path)
        self.assertTrue(path.is_file())
        path.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:
            server.bind(str(path))
            with self.assertRaises(ComponentError):
                self.runtime._prepare_socket(path)
            self.assertTrue(path.is_socket())
        self.home.chmod(0o755)
        with self.assertRaises(ComponentError):
            self.runtime._prepare_socket(target)
        self.assertTrue(target.is_socket())

    def test_stop_reaps_only_tracked_child(self):
        with subprocess.Popen(['/bin/sleep', '10']) as child:
            try:
                self.runtime._children[self.root] = child
                self.runtime.stop(self.home)
                self.assertIsNone(child.poll())
                self.runtime.stop(self.root)
                self.assertIsNotNone(child.returncode)
                self.assertNotIn(self.root, self.runtime._children)
                self.runtime.stop(self.root)
            finally:
                child.kill()
