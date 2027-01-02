"""Identity and disable provenance for the Ubuntu WebUI terminal."""
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import stat
import tempfile

from . import paths
from .components import ComponentError, _unique_keys
from .platform.linux import Linux

TERMINAL_LAUNCH = 'nohup "$ROOT/bin/open-terminal" run'
TERMINAL_REFUSE = """#!/bin/sh
# LocalLLM: the sandbox self-test failed, so the AI terminal is disabled. Run start.sh after fixing it.
echo "LocalLLM: AI terminal disabled because its sandbox check failed (see logs/configure.log)" >&2
exit 1
"""


def valid_id(mid):
    return isinstance(mid, str) and re.fullmatch(r'm_[0-9a-f]{8}', mid)


def record():
    path = Path(paths.STATE, 'terminal-state.json')
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None, False
    if not stat.S_ISREG(mode):
        raise ComponentError('Unsafe terminal state file')
    data = json.loads(path.read_text(), object_pairs_hook=_unique_keys)
    if not (isinstance(data, dict) and data.keys() == {'id', 'disabled'}
            and valid_id(data['id']) and type(data['disabled']) is bool):
        raise ComponentError('Invalid terminal state file')
    return data['id'], data['disabled']


def remember(mid, disabled):
    with tempfile.NamedTemporaryFile('w', dir=paths.STATE, prefix='.terminal-state.json.', delete=False) as out:
        json.dump({'id': mid, 'disabled': disabled}, out)
    try:
        os.replace(out.name, Path(paths.STATE, 'terminal-state.json'))
    finally:
        Path(out.name).unlink(missing_ok=True)


def machine_root(mid):
    if not valid_id(mid):
        raise ComponentError('Unexpected local machine ID')
    root = Path.home() / '.open-webui' / mid
    if root.resolve() != root or root.is_symlink() or root.parent.is_symlink():
        raise ComponentError('Unsafe machine root')
    return root


def check_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        raise ComponentError('Unsafe terminal file')


# WebUI 0.14.3 bootstrap.sh start.sh heredoc, including its final newline.
STOCK_SHA256 = 'f61ea80b6ee69cf70453ac5b6946f89568d35ba665dcfa5010fa8da339fd9e6b'


def launcher(root, workspace):
    start = root / 'start.sh'
    check_file(start)
    check_file(root / 'start_dir')
    if (root / 'start_dir').read_text().strip() != workspace or not os.access(start, os.X_OK):
        raise ComponentError('Unexpected terminal workspace or launcher permissions')
    body = start.read_bytes()
    if body == TERMINAL_REFUSE.encode():
        return TERMINAL_REFUSE
    flags = root / 'flags'
    if os.path.lexists(flags):
        check_file(flags)
        if flags.stat().st_size:
            raise ComponentError('Unsupported terminal flags')
    # Undo exactly one packager substitution, preserving the API key file prefix
    # and every other byte. Never accept the unmodified, unsandboxed script.
    command = Linux().terminal_launch()[0].encode()
    stock = body.replace(command, TERMINAL_LAUNCH.encode())
    if body.count(command) != 1 or hashlib.sha256(stock).hexdigest() != STOCK_SHA256:
        raise ComponentError('Unrecognized terminal launcher')
    return body.decode()


def owned_machine(connections: list[dict], workspace: str, recorded_id: str | None) -> str | None:
    mid = machine_identity(connections, workspace, recorded_id)
    if mid:
        launcher(machine_root(mid), workspace)
    return mid


def machine_identity(connections, workspace, recorded_id):
    """Check API identity separately so launcher damage cannot prevent rollback."""
    if not isinstance(connections, list) or str(Path(workspace).resolve()) != workspace:
        raise ComponentError('Unsafe terminal workspace or machine list')
    match = None
    ids = set()
    roots = set()
    for row in connections:
        if not isinstance(row, dict) or not isinstance(row.get('id'), str) or row['id'] in ids:
            raise ComponentError('Ambiguous machine list')
        mid = row['id']
        ids.add(mid)
        url = row.get('url')
        local = row.get('local')
        if not isinstance(url, str):
            raise ComponentError('Missing machine URL')
        if not local and not url.startswith('local://') and mid != recorded_id:
            continue
        if not isinstance(local, dict) or url != 'local://' + mid:
            raise ComponentError('Conflicting local machine identity')
        if not isinstance(local.get('root'), str) or not os.path.isabs(local['root']):
            raise ComponentError('Unexpected local machine root')
        canonical = os.path.realpath(local['root'])
        if canonical in roots:
            raise ComponentError('Machines share a terminal root')
        roots.add(canonical)
        if local.get('start_dir') != workspace and mid != recorded_id:
            continue
        root = machine_root(mid)
        if (match or recorded_id not in (None, mid) or local.get('start_dir') != workspace
                or local.get('root') != str(root) or type(row.get('enabled')) is not bool):
            raise ComponentError('Machine does not uniquely match this workspace')
        if local.get('flags'):
            raise ComponentError('Unsupported terminal flags')
        if recorded_id is None and row.get('name') != 'This computer (sandboxed workspace)':
            raise ComponentError('Unexpected terminal name; cannot adopt machine')
        match = mid
    if recorded_id and not match:
        raise ComponentError('Recorded terminal is missing or replaced')
    return match


def stop_owned(root):
    """Never run a writable stop script or signal a recycled PID from a stale file."""
    executable = root / 'bin/open-terminal'
    binary = os.fsencode(executable)
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            fd = os.pidfd_open(int(proc.name))
            try:
                if (proc / 'comm').read_text().strip() != 'open-terminal':
                    continue
                with (proc / 'cmdline').open('rb', buffering=0) as stream:
                    args = stream.read(4096 + len(binary) + 6).split(b'\0')
                if args[:2] == [binary, b'run']:
                    matches = (proc / 'exe').samefile(executable)
                elif args[1:3] == [binary, b'run']:
                    matches = (proc / 'exe').samefile(os.fsdecode(args[0]))
                else:
                    continue
                if not matches:
                    raise ComponentError('Cannot verify terminal executable')
                signal.pidfd_send_signal(fd, signal.SIGTERM)
                if not select.select([fd], [], [], 10)[0]:
                    raise ComponentError('Owned terminal did not stop')
            finally:
                os.close(fd)
        except (ProcessLookupError, FileNotFoundError):
            continue
