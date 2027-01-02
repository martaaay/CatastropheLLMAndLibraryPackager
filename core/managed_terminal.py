"""Native Open WebUI machine adapter. Only the sandbox runtime may launch this row."""
import asyncio
from contextlib import asynccontextmanager
from functools import wraps
from importlib import metadata
import inspect
import os
from pathlib import Path
import secrets
import stat
import sys
from urllib.parse import urlsplit

from . import components, compose, native_webui, paths, terminal_state
from .components import ComponentError


def _entry(mid, workspace):
    return {
        'id': mid, 'name': 'This computer (sandboxed workspace)',
        'url': 'local://' + mid, 'enabled': False, 'auth_type': 'bearer', 'key': '',
        'config': {'access_grants': []},
        'local': {'localllm': True, 'root': str(terminal_state.machine_root(mid)),
                  'start_dir': workspace, 'flags': '', 'status': 'pending'},
    }


def _marked(row):
    return isinstance(row.get('local'), dict) and 'localllm' in row['local']


def _select(rows, workspace, recorded, disabled, enabled):
    mid = terminal_state.machine_identity(rows, workspace, recorded)
    marked = [row for row in rows if _marked(row)]
    if not marked:
        if mid:
            return 'legacy', None
        return ('create' if enabled else 'off'), None
    if (len(marked) != 1 or marked[0]['id'] != mid or marked[0]['local']['localllm'] is not True
            or marked[0].get('key') or marked[0].get('ssh') is not None):
        raise ComponentError('Conflicting terminal ownership')
    row = marked[0]
    for other in rows:
        if (other is not row and other['url'].startswith(('ssh://', 'local://'))
                and urlsplit(other['url']).hostname == mid):
            raise ComponentError('Ambiguous machine URL')
    if not row['enabled'] and not (disabled and mid == recorded and row['local'].get('status') == 'pending'):
        return 'off', row  # disabled by an administrator, not by the component switch
    return ('start' if enabled else 'disable'), row


async def _select_after_stop(stop_active, list_connections, workspace):
    # An administrator can disable the machine while shutdown yields.
    await stop_active()
    if compose.enabled():
        raise ComponentError('Native terminal only')
    rows = await list_connections()
    recorded, disabled = terminal_state.record()
    enabled = components.load()['terminal']
    action, row = _select(rows, workspace, recorded, disabled, enabled)
    return action, row, rows


def _can_activate(pending, rows, workspace, record, enabled):
    return (record == (pending['id'], True)
            and _select(rows, workspace, *record, enabled) == ('start', pending))


async def _save_ready(pending, version, save_machine):
    ready = dict(pending, enabled=True, local=dict(pending['local'], version=version, status='ready'))
    # A failed save leaves the pending row disabled by us, not by an administrator.
    await save_machine(ready)
    terminal_state.remember(pending['id'], False)


def _socket_identity(path):
    info = path.lstat()
    if path.resolve() != path or not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise ComponentError('Unsafe terminal socket')
    return info.st_dev, info.st_ino


def _verify_socket(path, identity, child):
    if child is None or child.poll() is not None or _socket_identity(path) != identity:
        raise ComponentError('Terminal process unavailable')


def _socket_connection(row, mid, key):
    if (row.get('id') != mid or row.get('url') != 'local://' + mid
            or row.get('enabled') is not True or not _marked(row)
            or row['local']['localllm'] is not True):
        raise ComponentError('Unexpected WebSocket destination')
    return dict(row, key=key.decode('ascii'))


def _headers(headers, key):
    return {**{k: v for k, v in headers.items() if k.lower() != 'authorization'},
            'Authorization': 'Bearer ' + key.decode('ascii')}


def install(app):
    if not native_webui.supported(metadata.version('open-webui'), sys.platform, compose.enabled()):
        raise ComponentError('Unsupported terminal host')
    import aiohttp
    from fastapi import Depends
    from open_webui.env import DOCKER
    from open_webui.routers import machines
    from open_webui.utils.auth import get_admin_user
    from open_webui.utils.machines import MachineError, managed
    from . import terminal_runtime

    if DOCKER:
        raise ComponentError('Unsupported terminal host')
    workspace = paths.WORKSPACE
    lock = asyncio.Lock()
    active = {}
    stock_host = managed.open_host
    stock_open = managed.Tunnels._open
    stock_session = managed.MachineClient._session
    lifespan = app.router.lifespan_context

    def verified(mid):
        root, identity, key = active[mid]
        path = root / 'run/api.sock'
        _verify_socket(path, identity, terminal_runtime._children.get(root))
        if compose.enabled() or components.load()['terminal'] is not True:
            raise MachineError('Terminal unavailable')
        return str(path), key

    resolve_socket = machines._resolve_authenticated_connection

    async def authenticated_socket(ws, server_id):
        result = await resolve_socket(ws, server_id)
        if result is None or server_id not in active:
            return result
        # Open Terminal authenticates the first frame, not the upgrade headers.
        user, row, chat_id, token = result
        _, key = verified(server_id)
        return user, _socket_connection(row, server_id, key), chat_id, token

    async def open_host(machine):
        # Also covers callers that imported lifecycle functions before install.
        if _marked(machine) or machine['id'] in active:
            raise MachineError('Managed by LocalLLM')
        return await stock_host(machine)

    async def open_tunnel(self, machine):
        mid = machine['id']
        if mid not in active and not _marked(machine):
            return await stock_open(self, machine)
        if mid not in active or not machine['enabled'] or machine.get('local', {}).get('localllm') is not True:
            raise MachineError('Terminal unavailable')
        path, _ = verified(mid)
        return managed.Tunnel(None, path)

    async def session(self):
        mid = self.machine_id
        if mid not in active:
            return await stock_session(self)

        # A cached Tunnel bypasses _open. Check the current admin switch and
        # URL aliases before each request, including retries.
        action, row = _select(await managed.list_connections(), workspace, mid, False, True)
        if action != 'start' or not row['enabled']:
            raise aiohttp.ClientConnectionError('Terminal unavailable')

        # Both aiohttp HTTP and WebSocket handshakes use ClientRequest. Inject
        # only after connecting, never into caller headers, session defaults or URLs.
        class LocalRequest(aiohttp.ClientRequest):
            async def send(self, conn):
                path, key = verified(mid)
                if conn.transport.get_extra_info('socket').getpeername() != path:
                    raise aiohttp.ClientConnectionError('Unexpected terminal peer')
                original = self.headers
                self.headers = type(original)(_headers(original, key))
                try:
                    return await super().send(conn)
                finally:
                    # RequestInfo may retain a proxy to this mapping.
                    self.headers.pop('Authorization', None)
                    self.headers = original

        self.kwargs['request_class'] = LocalRequest
        return await stock_session(self)

    def guard(operation):
        signature = inspect.signature(operation)
        if 'machine_id' not in signature.parameters:
            raise ComponentError('Unsupported machine lifecycle')

        @wraps(operation)
        async def guarded(*args, **kwargs):
            mid = signature.bind(*args, **kwargs).arguments['machine_id']
            if mid in active or any(c['id'] == mid and _marked(c) for c in await managed.list_connections()):
                raise MachineError('Managed by LocalLLM')
            return await operation(*args, **kwargs)
        return guarded

    async def stop(root):
        active.pop(root.name, None)
        try:
            await managed.tunnels.drop(root.name)
        finally:
            await asyncio.to_thread(terminal_runtime.stop, root)

    async def stop_active():
        for root, _, _ in list(active.values()):
            await stop(root)

    async def reconcile(online):
        action, row, rows = await _select_after_stop(stop_active, managed.list_connections, workspace)
        if action == 'legacy' or (action == 'off' and not row):
            return action
        if action == 'create':
            mid = managed.new_id()
            row = _entry(mid, workspace)
            _select([*rows, row], workspace, None, False, True)
            root = terminal_state.machine_root(mid)
            root.parent.mkdir(mode=0o700, exist_ok=True)
            root.mkdir(mode=0o700)
        else:
            mid = row['id']
            root = terminal_state.machine_root(mid)
            if action == 'off':
                return 'off'

        pending = dict(row, enabled=False, local=dict(row['local'], status='pending'))
        await managed.save_machine(pending)
        terminal_state.remember(mid, True)
        await stop(root)
        if action == 'disable':
            return 'off'

        key = secrets.token_urlsafe(32).encode('ascii')
        try:
            task = asyncio.create_task(asyncio.to_thread(terminal_runtime.start, root, workspace, online, key))
            try:
                version = await asyncio.shield(task)
            except asyncio.CancelledError:
                await task  # a cancelled to_thread waiter cannot stop the worker
                raise
            identity = _socket_identity(root / 'run/api.sock')
            _verify_socket(root / 'run/api.sock', identity, terminal_runtime._children.get(root))
            fresh = await managed.list_connections()
            if (compose.enabled() or not version or not _can_activate(
                    pending, fresh, workspace, terminal_state.record(), components.load()['terminal'])):
                raise ComponentError('Terminal configuration changed')
            await _save_ready(pending, version, managed.save_machine)
            active[mid] = root, identity, key
            return 'ready'
        except BaseException:
            await stop(root)
            raise

    async def configure(online: bool = False, user=Depends(get_admin_user)):
        async with lock:
            try:
                state = await reconcile(online)
            except Exception:
                await stop_active()
                state = 'pending'
            return {'state': state}

    @asynccontextmanager
    async def lifecycle(app):
        try:
            async with lifespan(app) as state:
                yield state
        finally:
            async with lock:
                await stop_active()

    for name in ('provision', 'configure', 'install', 'restart'):
        setattr(managed, name, guard(getattr(managed, name)))
    managed.open_host = open_host
    machines._resolve_authenticated_connection = authenticated_socket
    managed.Tunnels._open = open_tunnel
    managed.MachineClient._session = session
    app.router.lifespan_context = lifecycle
    app.post('/api/v1/localllm/terminal')(configure)
    # WebUI may already have mounted its catch-all static app.
    app.router.routes.insert(0, app.router.routes.pop())
