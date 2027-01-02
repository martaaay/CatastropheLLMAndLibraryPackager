"""Native Linux Open Terminal lifecycle, owned by the WebUI process."""
import atexit
from email.parser import BytesHeaderParser
import errno
import http.client
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from . import paths
from .components import ComponentError
from .platform import linux_sandbox
from .terminal_state import valid_id

_VERSION = '0.19.4'
_children = {}
_lock = threading.RLock()
_quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _private(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ComponentError('Unsafe terminal directory')


def _validate_root(root, home):
    if (not root.is_absolute() or root.parent != home / '.open-webui'
            or not valid_id(root.name) or root.resolve() != root):
        raise ComponentError('Unsafe terminal root')
    parent = root.parent.stat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        raise ComponentError('Unsafe machine directory')
    _private(root)
    if os.path.lexists(root / 'run'):
        _private(root / 'run')


def _installer_environment(root, source):
    env = dict(HOME=str(root), PATH='/usr/bin:/bin', UV_NO_MODIFY_PATH='1',
               UV_MANAGED_PYTHON='1', UV_TOOL_DIR=str(root / 'tools'),
               UV_TOOL_BIN_DIR=str(root / 'bin'), UV_CACHE_DIR=str(root / 'cache'),
               UV_PYTHON_INSTALL_DIR=str(root / 'python'))
    proxies = {}
    for name in ('HTTP_PROXY', 'HTTPS_PROXY'):
        values = {source[k] for k in (name, name.lower()) if source.get(k)}
        if not values:
            continue
        value = values.pop()
        try:
            url = urlsplit(value)
            valid = (not values and url.scheme in ('http', 'https') and url.hostname
                     and url.username is None and url.port != 0 and url.path in ('', '/')
                     and not url.query and not url.fragment and not re.search(r'[\s\\%]', value))
        except ValueError:
            valid = False
        if not valid:
            raise ComponentError('Expected a credential-free HTTP(S) proxy')
        proxies[name] = value
    if proxies:
        default = next(iter(proxies.values()))
        for name in ('HTTP_PROXY', 'HTTPS_PROXY'):
            env[name] = proxies.get(name, default)
    return env


def _prepare_install(root, online):
    marker = root / '.installing'
    if not os.path.lexists(marker) and any(root.iterdir()):
        return False
    if not online:
        raise ComponentError('Terminal not installed; initial setup requires internet')
    if not os.path.lexists(marker):
        marker.mkdir(mode=0o700)
    _private(marker)
    # uv may reuse partial environments, including interpreter and cache links.
    for path in root.rglob('*'):
        if path.is_symlink() and not path.resolve().is_relative_to(root):
            raise ComponentError('Unsafe partial terminal installation')
    for child in root.iterdir():
        if child.is_symlink() or not child.is_dir() or child.name == 'run':
            raise ComponentError('Unsafe partial terminal installation')
    return True


def _installation(root, online):
    installing = _prepare_install(root, online)
    if installing:
        uv = shutil.which('uv')
        if not uv:
            raise ComponentError('Terminal installation requires uv')
        env = _installer_environment(root, os.environ)
        subprocess.run([os.path.abspath(uv), 'tool', 'install', '--force', '--no-config', '--python', '3.12',
                        'open-terminal==' + _VERSION], cwd=root, env=env, check=True,
                       stdin=subprocess.DEVNULL, timeout=600, **_quiet)

    tool = root / 'tools/open-terminal'
    launcher = root / 'bin/open-terminal'
    entry = tool / 'bin/open-terminal'
    metadata = list(tool.glob('lib/python3.12/site-packages/open_terminal-*.dist-info/METADATA'))
    python = (tool / 'bin/python').resolve()
    if (not (python.is_relative_to(root / 'python') or python.is_relative_to(tool / 'bin'))
            or not python.is_file() or not os.access(python, os.X_OK)
            or python.stat().st_uid != os.getuid() or python.stat().st_mode & 0o022
            or len(metadata) != 1 or metadata[0].resolve() != metadata[0]
            or launcher.resolve() != entry or not entry.is_file() or not os.access(entry, os.X_OK)):
        raise ComponentError('Invalid terminal installation')
    with metadata[0].open('rb') as stream:
        headers = BytesHeaderParser().parse(stream)
    if headers.get_all('Name') != ['open-terminal'] or headers.get_all('Version') != [_VERSION]:
        raise ComponentError('Unexpected terminal package or version')
    if installing:
        (root / '.installing').rmdir()
    return _VERSION


def _server_command(root):
    # The CLI exports the key. Let env.py resolve _FILE directly instead.
    return [root / 'tools/open-terminal/bin/python', '-I', '-c',
            'import sys; from open_terminal.ipc import run_server; run_server(sys.argv[1])',
            root / 'run/api.sock']


def _profile(root, workspace, *, ipc=True):
    work = Path(workspace)
    if (workspace != paths.WORKSPACE or str(work.resolve()) != workspace
            or root.is_relative_to(work) or work.is_relative_to(root)):
        raise ComponentError('Unexpected terminal workspace')
    # Keep the shared isolation policy, but omit developer caches, dotfiles
    # and additional host shares. Mount the install read-only before IPC.
    args = ['--die-with-parent', '--new-session']
    source = iter(linux_sandbox.build_args('terminal', workspace))
    for option in source:
        if option in ('--bind-try', '--ro-bind-try', '--bind'):
            next(source)
            next(source)
        else:
            args.append(option)
    args += ['--bind', workspace, workspace, '--ro-bind', str(root), str(root),
             '--dir', '/tmp/home']
    return args + _ipc_mount(root) if ipc else args


def _ipc_mount(root):
    run = str(root / 'run')
    return ['--bind', run, run]


def _environment():
    return dict(HOME='/tmp/home', PATH='/usr/bin:/bin', LANG='C.UTF-8',
                PYTHON_DOTENV_DISABLED='1', PYTHONNOUSERSITE='1',
                OPEN_TERMINAL_API_KEY_FILE='/proc/self/fd/0')


def _key_pipe(key):
    # Bound the write below Linux PIPE_BUF so it completes before spawn.
    if not isinstance(key, bytes) or not re.fullmatch(rb'[!-~]{1,1024}', key):
        raise ComponentError('Invalid terminal key')
    read, write = os.pipe()
    reader = os.fdopen(read, 'rb')
    try:
        with os.fdopen(write, 'wb') as writer:
            writer.write(key)
        return reader
    except BaseException:
        reader.close()
        raise


_PROBE = """
import os, sys, tempfile
root, workspace, sentinel, network, software, phase = sys.argv[1:]
def readonly(path):
    return os.statvfs(path).f_flag & os.ST_RDONLY
if set(os.environ) - {'HOME', 'PATH', 'LANG', 'PYTHON_DOTENV_DISABLED',
                      'PYTHONNOUSERSITE', 'OPEN_TERMINAL_API_KEY_FILE', 'PWD'}:
    sys.exit('Unexpected environment')
if os.getcwd() != workspace or readonly(workspace):
    sys.exit('Invalid workspace')
with tempfile.NamedTemporaryFile(dir=workspace) as probe:
    probe.write(b'check')
try:
    os.lstat(sentinel)
except FileNotFoundError:
    pass
else:
    sys.exit('Host file visible')
if network and os.stat('/proc/self/ns/net').st_ino == int(network):
    sys.exit('Shared network')
if software:
    if not readonly(software):
        sys.exit('Writable software')
    with os.scandir(software) as entries:
        next(entries, None)
if not readonly(root):
    sys.exit('Writable installation')
if phase == 'installed':
    python = root + '/tools/open-terminal/bin/python'
    if readonly(root + '/run') or not readonly(python) or not os.access(python, os.X_OK):
        sys.exit('Invalid terminal mounts')
"""


def _check_sandbox(command, env, root, workspace, phase):
    network = ''
    if paths.sandbox_setting('TERMINAL_INTERNET') != 'yes':
        network = str(os.stat('/proc/self/ns/net').st_ino)
    software = paths.SOFTWARE if os.path.isdir(paths.SOFTWARE) else ''
    # A sibling is outside the machine mount and leaves a fresh install empty.
    with tempfile.NamedTemporaryFile(dir=root.parent) as sentinel:
        result = subprocess.run(
            [*command, '--', '/usr/bin/python3', '-I', '-c', _PROBE,
             root, workspace, sentinel.name, network, software, phase],
            env=env, stdin=subprocess.DEVNULL, timeout=30, **_quiet)
        if result.returncode:
            raise ComponentError('Terminal sandbox self-test failed')


def _status(path, key):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(1)
        sock.connect(str(path))
        auth = b'Authorization: Bearer ' + key + b'\r\n' if key else b''
        sock.sendall(b'GET /api/terminals HTTP/1.1\r\nHost: localhost\r\n'
                     + auth + b'Connection: close\r\n\r\n')
        with http.client.HTTPResponse(sock) as response:
            response.begin()
            return response.status


def _wait(child, path, key):
    deadline = time.monotonic() + 30
    while child.poll() is None and time.monotonic() < deadline:
        try:
            if (_status(path, None) in (401, 403) and _status(path, key) == 200
                    and child.poll() is None):
                return
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.2)
    raise ComponentError('Sandboxed terminal did not authenticate')


def _prepare_socket(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    _private(path.parent)
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1):
        raise ComponentError('Unsafe terminal socket')
    with socket.socket(socket.AF_UNIX) as probe:
        probe.setblocking(False)
        if probe.connect_ex(str(path)) != errno.ECONNREFUSED:
            raise ComponentError('Terminal socket already exists')
    # A replacement endpoint has not been probed.
    if path.lstat() != info:
        raise ComponentError('Terminal socket changed')
    path.unlink()


def stop(root):
    with _lock:
        child = _children.get(root)
        if child is None:
            return
        child.terminate()
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        del _children[root]
        path = root / 'run/api.sock'
        if path.parent.resolve() == path.parent:
            try:
                _prepare_socket(path)
            except (ComponentError, OSError):
                # Leave uncertain endpoints alone, including on failed startup.
                pass


def start(root: Path, workspace: str, online: bool, key: bytes) -> str:
    with _lock:
        if root in _children:
            raise ComponentError('Terminal already started')
        try:
            if (not sys.platform.startswith('linux') or os.environ.get('LOCALLLM_COMPOSE')
                    or Path('/.dockerenv').exists()):
                raise ComponentError('Terminal requires native Linux')
            _validate_root(root, Path.home())
            bwrap = linux_sandbox.bwrap()
            if not bwrap:
                raise ComponentError('Terminal requires bubblewrap')
            command = [bwrap, *_profile(root, workspace, ipc=False)]
            env = _environment()
            path = root / 'run/api.sock'
            if len(os.fsencode(path)) > 107:
                raise ComponentError('Terminal socket path too long')
            _prepare_socket(path)
            with _key_pipe(key) as reader:
                Path(workspace).mkdir(parents=True, exist_ok=True)
                _check_sandbox(command, env, root, workspace, 'preflight')
                version = _installation(root, online)
                path.parent.mkdir(mode=0o700, exist_ok=True)
                _private(path.parent)
                command += _ipc_mount(root)
                _check_sandbox(command, env, root, workspace, 'installed')
                _children[root] = subprocess.Popen(
                    [*command, '--', *_server_command(root)],
                    env=env, stdin=reader, **_quiet)
            _wait(_children[root], path, key)
            return version
        except BaseException as exc:
            stop(root)
            if isinstance(exc, ComponentError) or not isinstance(exc, Exception):
                raise
            raise ComponentError('Cannot start sandboxed terminal') from None


@atexit.register
def _shutdown():
    for root in list(_children):
        stop(root)
