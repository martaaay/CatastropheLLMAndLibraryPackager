"""Start / stop / status / sync for the offline services.
  AI chat -> http://localhost:3000    Library -> http://localhost:8090    (Ollama on 11434)"""
import os
import sys
import time

from . import compose, library, native_webui, ollama, paths
from .cli import component_choices
from .platform import current
from .util import (capture, clear_pid, http_ok, human, kill, logged, now, online, pid_running, port_busy, read_pid,
                   run, say, spawn, wait, which, write_pid)

CHAT_URL = f"http://localhost:{paths.CHAT_PORT}"
LIBRARY_URL = f"http://localhost:{paths.LIBRARY_PORT}"


def chat_up():
    return http_ok(f"http://127.0.0.1:{paths.CHAT_PORT}/health")


def ollama_up():
    return http_ok(f"http://127.0.0.1:{paths.OLLAMA_PORT}/api/version")


# ------------------------------------------------------------------ library server
def stop_library():
    kill(read_pid("kiwix"))
    clear_pid("kiwix")
    current().kill_matching(f"kiwix-serve.*{paths.LIBRARY_PORT}")


def start_library():
    z = library.zims()
    kiwix = current().kiwix_serve()
    if not z or not kiwix:
        say("Library: no finished ZIM files yet (or kiwix-serve missing)")
        return False
    stop_library()
    wait(lambda: not port_busy(paths.LIBRARY_PORT), 15)
    p = spawn([kiwix, "--address", "127.0.0.1", "--port", str(paths.LIBRARY_PORT), *z], "kiwix.log")
    write_pid("kiwix", p.pid)
    say(f"Library: {LIBRARY_URL}  ({len(z)} collections)")
    return True


# ------------------------------------------------------------------ chat
# Milestones Open WebUI writes to its log while starting: (log text, percent, label)
STEPS = [
    ("Resolved", 4, "Checking for chat app updates"),
    ("Installed", 12, "Installing chat app update"),
    ("WEBUI_SECRET_KEY", 18, "Loading settings"),
    ("alembic", 28, "Updating chat database"),
    ("Embedding model set", 40, "Setting up document search"),
    ("Started server process", 55, "Starting web server"),
    ("Waiting for application startup", 65, "Loading the app"),
    ("building the best AI", 78, "Loading the app"),
    ("Installing external dependencies", 86, "Loading tools"),
    ("Scheduler worker started", 94, "Almost ready"),
]


def _progress(proc, log):
    spin, t0, floor, label, last = "|/-\\", time.time(), 0, "Starting chat app", time.time()
    i = 0
    while True:
        cur = 0
        if chat_up():
            cur, label = 100, "Chat is ready"
        else:
            try:
                text = open(log, errors="replace").read()
            except FileNotFoundError:
                text = ""
            for key, pct, lbl in STEPS:
                if pct > floor and key in text:
                    floor, label, last = pct, lbl, time.time()
            creep = min(9, int((time.time() - last) / 3))   # 1% every 3s past the last milestone, max 9%
            cur = min(99, floor + creep)
        filled = cur * 30 // 100
        el = int(time.time() - t0)
        sys.stdout.write(f"\r  {spin[i % 4]} [{'#' * filled}{'.' * (30 - filled)}] {cur:3d}%  {label:<34} {el:3d}s ")
        sys.stdout.flush()
        i += 1
        if cur >= 100:
            say()
            return True
        if proc.poll() is not None:
            say()
            say("!! The chat app stopped while starting. Last lines of logs/webui.log:")
            say("".join(open(log, errors="replace").readlines()[-15:]))
            return False
        if el > 600:
            say()
            say("!! Chat is taking over 10 minutes. Check logs/webui.log")
            return False
        time.sleep(0.5)


def webui_command(uvx, platform, in_compose, online):
    if native_webui.native_linux(platform, in_compose):
        return [*native_webui.interpreter(uvx, online), native_webui.__file__,
                "--open-webui-port", str(paths.CHAT_PORT)]
    spec, opt = ("open-webui@latest", []) if online else ("open-webui", ["--offline"])
    return [uvx, *opt, "--python", "3.11", spec, "serve", "--host", "127.0.0.1", "--port", str(paths.CHAT_PORT)]


def start_chat(is_online):
    if chat_up():
        say(f"AI chat: already running at {CHAT_URL}")
        return True
    if port_busy(paths.CHAT_PORT):   # an old copy may still be shutting down
        sys.stdout.write("Waiting for the previous chat to finish shutting down")
        wait(lambda: not port_busy(paths.CHAT_PORT), 30, tick=lambda: (sys.stdout.write("."), sys.stdout.flush()))
        say()
        if port_busy(paths.CHAT_PORT):
            kill(read_pid("webui"), force=True)
            current().kill_matching("open-webui", force=True)
            time.sleep(1)
    env = {
        "DATA_DIR": paths.WEBUI_DATA, "STATIC_DIR": paths.WEBUI_STATIC, "WEBUI_STATIC_DIR": paths.WEBUI_STATIC,
        "OLLAMA_BASE_URL": f"http://localhost:{paths.OLLAMA_PORT}",
        "WEBUI_AUTH": "False", "OFFLINE_MODE": "True", "HF_HUB_OFFLINE": "1",
        "RAG_EMBEDDING_ENGINE": "ollama", "RAG_EMBEDDING_MODEL": "nomic-embed-text",
        "CORS_ALLOW_ORIGIN": f"http://localhost:{paths.CHAT_PORT};http://127.0.0.1:{paths.CHAT_PORT}",
        "ENABLE_FOLLOW_UP_GENERATION": "False",
    }
    if ollama.external_model():
        url = f"http://127.0.0.1:{paths.OLLAMA_PORT}"
        env.update(OLLAMA_BASE_URL=url, OLLAMA_BASE_URLS=url, RAG_EMBEDDING_MODEL_AUTO_UPDATE="False")
    command = webui_command(which("uvx") or "uvx", sys.platform, compose.enabled(), is_online)
    p = spawn(command, "webui.log", extra_env=env)
    write_pid("webui", p.pid)
    if not _progress(p, os.path.join(paths.LOGS, "webui.log")):
        return False
    say(f"AI chat: {CHAT_URL}")
    return True


def write_workspace_shell():
    """The chat's AI terminal uses workspace/ as its home: make its shells load the offline software
    library, so pip/npm/uv install from the local copies without being told."""
    import stat
    import tempfile
    from .software_env import shell_rc

    try:
        os.mkdir(paths.WORKSPACE)
    except FileExistsError:
        pass
    except OSError:
        return
    try:
        workspace = os.open(paths.WORKSPACE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return

    def refresh(name, rc):
        try:
            entry = os.stat(name, dir_fd=workspace, follow_symlinks=False)
        except FileNotFoundError:
            entry = None
        if entry is not None:
            if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
                return
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(name, flags, dir_fd=workspace), "rb") as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not os.path.samestat(entry, info):
                    return
                # Generated startup files are small; never read unbounded terminal data.
                body = source.read(65537)
                if len(body) > 65536 or body == rc:
                    return
                if body and b"LocalLLM offline software" not in body:
                    return

        # Stage outside the terminal's writable directory. Even a late link
        # swap cannot redirect a write: publication never opens the destination.
        with tempfile.TemporaryDirectory(dir=os.path.dirname(paths.WORKSPACE)) as staging:
            staged = os.path.join(staging, name)
            with open(staged, "xb") as tmp:
                tmp.write(rc)
            if entry is None:
                os.link(staged, name, dst_dir_fd=workspace)
            else:
                current = os.stat(name, dir_fd=workspace, follow_symlinks=False)
                if (os.path.samestat(info, current) and current.st_nlink == 1
                        and current.st_ctime_ns == info.st_ctime_ns):
                    os.replace(staged, name, dst_dir_fd=workspace)

    try:
        rc = shell_rc(force_offline=paths.sandbox_setting("TERMINAL_INTERNET") != "yes")
        for name in (".zshrc", ".bashrc", ".profile"):
            try:
                refresh(name, rc.encode())
            except OSError:
                continue  # Shell setup must not prevent chat startup.
    finally:
        os.close(workspace)


def start(library_only=False, open_browser=True):
    main = ollama.external_model()
    choices = component_choices()
    if main and not library_only:
        ollama.check_external(main)
    paths.ensure_dirs(paths.LOGS, paths.WEBUI_DATA, paths.WEBUI_STATIC)
    is_online = online()
    if not main:
        current().start_ollama()
    start_library()
    if library_only:
        return 0
    if not start_chat(is_online):
        return 1
    if choices["terminal"]:
        write_workspace_shell()
    if not main:
        from .hardware import auto_choose
        auto_choose()   # e.g. a boot card on a new PC: use installed models that fit its graphics card
    say("Connecting chat to the offline library...")
    rc = run([sys.executable, os.path.join(paths.ROOT, "configure-webui.py"), "60"],
             extra_env={"LOCALLLM_ONLINE": "1" if is_online else "0"},
             also_log=os.path.join(paths.LOGS, "configure.log"))
    if main and rc:
        return 1
    if choices["desktop"] and open_browser and not os.environ.get("LOCALLLM_NO_BROWSER"):
        current().open_url(CHAT_URL)
    return 0


# ------------------------------------------------------------------ stop
def stop():
    """Stops the library and chat servers (Ollama keeps running) and waits until they've exited."""
    plat = current()

    def kill_all(force=False):
        for name in ("kiwix", "webui"):
            kill(read_pid(name), force=force)
        plat.kill_matching(f"kiwix-serve.*{paths.LIBRARY_PORT}", force=force)
        plat.kill_matching("open-webui", force=force)

    kill_all()
    sys.stdout.write("Stopping")
    sys.stdout.flush()
    ok = wait(lambda: not port_busy(paths.CHAT_PORT) and not port_busy(paths.LIBRARY_PORT), 30,
              tick=lambda: (sys.stdout.write("."), sys.stdout.flush()))
    if ok:
        say(" done.")
    else:
        say(" forcing.")
        kill_all(force=True)
        time.sleep(1)
    clear_pid("kiwix")
    clear_pid("webui")
    say("Stopped library and chat (Ollama left running).")
    return 0


# ------------------------------------------------------------------ status
def status():
    say("== Library (finished):")
    for z in sorted(library.zims(), key=os.path.getsize, reverse=True):
        say(f"  {human(os.path.getsize(z))}\t{os.path.basename(z)}")
    say("== In progress:")
    for part in [os.path.join(paths.LIB, f) for f in os.listdir(paths.LIB) if f.endswith(".part")] if os.path.isdir(paths.LIB) else []:
        say(f"  {human(os.path.getsize(part))}\t{os.path.basename(part)}")
    total = sum(os.path.getsize(os.path.join(paths.LIB, f)) for f in os.listdir(paths.LIB)) if os.path.isdir(paths.LIB) else 0
    say(f"== Total:\n{human(total)}\t{paths.LIB}")
    say("== Downloader: RUNNING" if library.downloading() else "== Downloader: not running")
    say(f"== Chat: {'running at ' + CHAT_URL if chat_up() else 'not running'}")
    say(f"== Library server: {'running at ' + LIBRARY_URL if http_ok(LIBRARY_URL.replace('localhost', '127.0.0.1') + '/') else 'not running'}")
    say("== Models:")
    main = ollama.external_model()
    if main:
        say(f"  External Ollama: {main}, nomic-embed-text")
        ollama.check_external(main)
        say("  Both models available")
        return 0
    rc, out = capture(["ollama", "list"])
    say(out.rstrip() if rc == 0 else "  (Ollama not running)")
    return 0


# ------------------------------------------------------------------ sync (monthly or on demand)
def sync():
    """Newer library releases + model updates, then reloads the library server if anything changed."""
    main = ollama.external_model()
    from .hardware import coding_only_tags
    component_choices()
    with logged("sync.log"):
        say(f"##### sync {now()}")
        library.download()
        if main:
            say("Skipping model updates (external Ollama)")
        else:
            excluded = coding_only_tags()
            rc, out = capture(["ollama", "list"])
            if rc == 0:
                for line in out.splitlines()[1:]:
                    fields = line.split()
                    if fields and ollama.canonical(fields[0]) not in excluded:
                        run(["ollama", "pull", fields[0]])
        if os.path.exists(library.UPDATED_FLAG):
            os.remove(library.UPDATED_FLAG)
            if pid_running("kiwix") or port_busy(paths.LIBRARY_PORT):
                start_library()
        say(f"##### sync done {now()}")
    return 0
