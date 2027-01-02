#!/usr/bin/env python3
"""LocalLLM Control Panel: a local web UI for setup, the offline library, models and documents.
Standard library only. Published on loopback; every action needs a per-run secret token, and
requests with a foreign Host/Origin are refused (protects against other websites poking it)."""
import glob
import http.server
import importlib
import json
import os
import re
import secrets
import shutil
import signal
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

PANEL = os.path.dirname(os.path.abspath(__file__))
HERE = os.path.dirname(PANEL)
HOME = os.path.expanduser("~")
LIB = os.path.join(HERE, "library")
LOGS = None  # set below, after core is importable
CATALOG = os.path.join(HERE, "library-catalog.json")
SELECTION = os.path.join(HERE, "library-selection.json")
SELECTION_TXT = os.path.join(HERE, "library-selection.txt")
PORT = int(os.environ.get("PANEL_PORT", "8899"))
TOKEN = secrets.token_urlsafe(24)
KIWIX = "https://download.kiwix.org/zim"
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
sys.path.insert(0, HERE)
from core import components  # noqa: E402
from core import model_plan  # noqa: E402
from core import coding as core_coding  # noqa: E402  (shared logic with the scripts)
from core import library as core_library  # noqa: E402
from core import util as core_util  # noqa: E402
from core.platform import current as platform  # noqa: E402
from core import hardware as core_hardware  # noqa: E402

from core import compose, ollama  # noqa: E402
from core import paths as core_paths  # noqa: E402
CLI = os.path.join(HERE, "localllm.py")
LOGS = core_paths.LOGS
WORKSPACE = core_paths.WORKSPACE
if compose.enabled():
    if PORT == 80:
        ALLOWED_HOSTS.update(("localhost", "127.0.0.1"))
    LIB = core_paths.LIB
    SELECTION = os.path.join(core_paths.STATE, "library-selection.json")
    SELECTION_TXT = core_paths.LIBRARY_SELECTION
    webui = importlib.import_module("configure-webui")
    ENV = os.environ.copy()
else:
    ENV = core_util.env({"LOCALLLM_NO_BROWSER": "1"})
if ENV.get("LOCALLLM_STATE"):
    ENV["LOCALLLM_STATE"] = core_paths.STATE  # Jobs run from HERE, not the panel's launch directory.
PATH = ENV["PATH"]
COMPONENTS = sys.platform.startswith("linux") and not compose.enabled()


os.makedirs(LOGS, exist_ok=True)
if not compose.enabled():
    os.makedirs(LIB, exist_ok=True)


# ---------------------------------------------------------------- helpers
def http_ok(url, timeout=2):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= r.status < 400
    except Exception:
        return False


def http_json(url, timeout=3):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def curl(url, timeout=20):
    """Uses the system curl (system certificate store) rather than Python's TLS."""
    try:
        p = subprocess.run(["curl", "-fsL", "-m", str(timeout), url], capture_output=True, timeout=timeout + 5)
        return p.stdout.decode("utf-8", "replace") if p.returncode == 0 else None
    except Exception:
        return None


_online = {"t": 0, "v": False}


def online():
    if time.time() - _online["t"] > 60:
        _online["v"] = subprocess.run(["curl", "-s", "-m", "4", "-o", "/dev/null", "https://download.kiwix.org/"],
                                      capture_output=True).returncode == 0
        _online["t"] = time.time()
    return _online["v"]


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024


def size_to_bytes(s):
    m = re.match(r"([\d.]+)\s*([KMGT])?", s or "")
    if not m:
        return None
    return float(m.group(1)) * {None: 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}[m.group(2)]


def which(name):
    return shutil.which(name, path=PATH)


# ---------------------------------------------------------------- jobs
class Job:
    def __init__(self, key, title, argv, env=None):
        self.id = secrets.token_hex(4)
        self.key, self.title, self.argv = key, title, argv
        self.env = dict(ENV, **(env or {}))
        self.lines, self.status, self.rc = [], "running", None
        self.started, self.ended, self.proc = time.time(), None, None
        self.again = False

    def run(self):
        while True:
            self._run_once()
            if not self.again or self.status != "done":
                break
            self.again = False
            self.status = "running"
            self.lines.append("--- settings changed while running: applying again ---")

    def _run_once(self):
        try:
            self.proc = subprocess.Popen(self.argv, cwd=HERE, env=self.env, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
            buf = b""
            while True:
                chunk = self.proc.stdout.read1(4096) if hasattr(self.proc.stdout, "read1") else self.proc.stdout.read(4096)
                if not chunk:
                    break
                buf += chunk
                parts = re.split(rb"[\r\n]", buf)
                buf = parts.pop()
                for p in parts:
                    line = re.sub(r"\x1b\[[0-9;]*m", "", p.decode("utf-8", "replace")).rstrip()
                    if line:
                        self.lines.append(line)
                if len(self.lines) > 4000:
                    self.lines = self.lines[-3000:]
            if buf.strip():
                self.lines.append(buf.decode("utf-8", "replace"))
            self.proc.stdout.close()
            self.rc = self.proc.wait()
            self.status = "done" if self.rc == 0 else ("stopped" if self.status == "stopping" else "failed")
        except Exception as e:
            self.lines.append(f"!! {e}")
            self.status = "failed"
        self.ended = time.time()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.status = "stopping"
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except Exception:
                pass

    def summary(self):
        return {"id": self.id, "key": self.key, "title": self.title, "status": self.status, "rc": self.rc,
                "started": self.started, "ended": self.ended, "last": self.lines[-1] if self.lines else ""}


JOBS = []
JOBS_LOCK = threading.Lock()


def start_job(key, title, argv, env=None, rerun=False):
    """rerun=True: if the same task is already running, run it once more when it finishes
    (used when settings change mid-run, so the newest settings are always applied)."""
    with JOBS_LOCK:
        if key == "coding":
            require_coding()
        for j in JOBS:
            if j.key == key and j.status in ("running", "stopping"):
                if rerun:
                    j.again = True
                return j, False
        j = Job(key, title, argv, env)
        JOBS.append(j)
        JOBS[:] = [j for j in JOBS[:-30] if j.status in ("running", "stopping")] + JOBS[-30:]
    threading.Thread(target=j.run, daemon=True).start()
    return j, True


def running(key):
    return any(j.key == key and j.status == "running" for j in JOBS)


def core(command, *args):
    """argv for a LocalLLM command (same code the scripts run)."""
    return [sys.executable, CLI, command, *args]


# ---------------------------------------------------------------- library
def load_catalog():
    with open(CATALOG) as f:
        return json.load(f)


def load_selection(cat):
    try:
        with open(SELECTION) as f:
            return set(json.load(f).get("selected", []))
    except Exception:
        if compose.enabled():
            return set()
        return {i["id"] for i in cat["items"] if i.get("default")}


def write_items_file(path, items):
    with open(path, "w") as f:
        f.write("# folder|prefix[,fallback]  (written by the control panel)\n")
        for i in items:
            f.write(f'{i["folder"]}|{",".join(i["prefixes"])}\n')


def save_selection(cat, ids):
    ids = [i for i in ids if any(c["id"] == i for c in cat["items"])]
    with open(SELECTION, "w") as f:
        json.dump({"selected": ids}, f, indent=1)
    write_items_file(SELECTION_TXT, [c for c in cat["items"] if c["id"] in ids])


_listings = {}  # folder -> (time, text)


def listing(folder, refresh=False):
    t, txt = _listings.get(folder, (0, None))
    if refresh or txt is None or time.time() - t > 1800:
        if online():
            new = curl(f"{KIWIX}/{folder}/")
            if new:
                _listings[folder] = (time.time(), new)
                return new
        return txt
    return txt


def latest_available(item, refresh=False):
    txt = listing(item["folder"], refresh)
    if not txt:
        return None
    for p in item["prefixes"]:
        esc = re.escape(p)
        names = sorted(set(re.findall(rf"({esc}\d{{4}}-\d{{2}}\.zim)\"", txt)))
        if names:
            name = names[-1]
            m = re.search(re.escape(name) + r'".{0,400}?(\d{4}-\d{2}-\d{2} \d{2}:\d{2}).{0,80}?\b(\d+(?:\.\d+)?[KMGT])\b', txt, re.S)
            return {"file": name, "size": size_to_bytes(m.group(2)) if m else None}
    return None


def installed_files(item):
    files, parts = [], []
    for p in item["prefixes"]:
        files += glob.glob(os.path.join(LIB, glob.escape(p) + "[0-9][0-9][0-9][0-9]-[0-9][0-9].zim"))
        parts += glob.glob(os.path.join(LIB, glob.escape(p) + "[0-9][0-9][0-9][0-9]-[0-9][0-9].zim.part"))
    return sorted(files), sorted(parts)


def library_state(refresh=False):
    cat = load_catalog()
    sel = load_selection(cat)
    out, total_installed = [], 0
    for item in cat["items"]:
        files, parts = installed_files(item)
        inst = os.path.basename(files[-1]) if files else None
        size = sum(os.path.getsize(f) for f in files)
        total_installed += size
        latest = latest_available(item, refresh)
        part = None
        if parts:
            pf = parts[-1]
            psize = os.path.getsize(pf)
            want = latest["size"] if latest and latest["file"] == os.path.basename(pf)[:-5] else None
            part = {"file": os.path.basename(pf), "bytes": psize, "pct": round(100 * psize / want, 1) if want else None}
        state = "installed" if inst else "missing"
        if inst and latest and latest["file"] != inst and latest["file"] > inst:
            state = "update"
        if part:
            state = "downloading" if running("library") else "partial"
        out.append(dict(item, selected=item["id"] in sel, installed=inst, installed_bytes=size,
                        latest=latest["file"] if latest else None,
                        latest_bytes=latest["size"] if latest else None, part=part, state=state))
    du = shutil.disk_usage(HERE)
    return {"categories": cat["categories"], "items": out, "installed_bytes": total_installed,
            "disk_free": du.free, "online": online(), "downloading": running("library"),
            "downloader_elsewhere": not running("library") and core_library.downloading()}


def download(ids, force=False):
    cat = load_catalog()
    items = [c for c in cat["items"] if c["id"] in ids]
    if not items:
        return None, "Nothing selected"
    if force:
        for item in items:
            files, parts = installed_files(item)
            for f in files + parts:
                os.remove(f)
    path = os.path.join(LOGS, ".panel-items.txt")
    write_items_file(path, items)
    title = f"Download {items[0]['title']}" if len(items) == 1 else f"Download {len(items)} collections"
    j, new = start_job("library", title, core("library", "--items-file", path, "--reload"))
    return j, None if new else "A library download is already running"


def remove(ids):
    cat = load_catalog()
    removed = []
    for item in cat["items"]:
        if item["id"] in ids:
            files, parts = installed_files(item)
            for f in files + parts:
                os.remove(f)
                removed.append(os.path.basename(f))
    j, _ = start_job("library-reload", "Reload library server", core("start", "--library-only"))
    return removed


# ---------------------------------------------------------------- AI folders
FOLDERS_FILE = core_paths.ALLOWED_FOLDERS
FOLDERS_HEADER = ("# Folders (besides workspace/) that the AI terminal and coding agent may read AND write.\n"
                  "# Managed by the control panel (AI folders tab); you can also edit this file.\n")


def read_folders():
    out = []
    try:
        for line in open(FOLDERS_FILE):
            line = line.split("#", 1)[0].strip()
            if line:
                out.append(line)
    except FileNotFoundError:
        pass
    return out


def write_folders(folders):
    with open(FOLDERS_FILE, "w") as f:
        f.write(FOLDERS_HEADER + "".join(x + "\n" for x in folders))


def folder_refusal(path):
    return core_coding.refusal(path)


def pick_folder():
    """Shows the system folder picker; returns the chosen path or None if cancelled."""
    return platform().choose_folder("Choose a folder the AI may read and change. It won't see anything else.")


def folders_state():
    rows = []
    for f in read_folders():
        rows.append({"path": f, "name": os.path.basename(f), "exists": os.path.isdir(f),
                     "git": os.path.isdir(os.path.join(f, ".git"))})
    return {"workspace": WORKSPACE, "folders": rows}


def open_coding_agent(path):
    """Opens a terminal window running the sandboxed coding agent on this folder."""
    lines = [f"exec bash {shq(os.path.join(HERE, 'code.sh'))} {shq(path)}"]
    if COMPONENTS:
        lines.insert(0, f"export LOCALLLM_STATE={shq(core_paths.STATE)}")
    platform().open_terminal(lines, title="Coding agent")


def shq(s):
    return "'" + s.replace("'", "'\\''") + "'"


# ---------------------------------------------------------------- update checks
SETTINGS = os.path.join(HERE, "settings.json")
UPDATES = os.path.join(LOGS, "updates.json")
CHECK_EVERY = 24 * 3600


def load_settings():
    try:
        with open(SETTINGS) as f:
            s = json.load(f)
    except Exception:
        s = {}
    s.setdefault("check_updates", True)   # look for updates once a day when online (no downloading)
    s.setdefault("notify", True)          # Mac notification when new updates are found
    s["auto_update"] = platform().monthly_scheduled()  # monthly automatic download (off unless turned on)
    return s


def save_settings(s):
    keep = {k: bool(s[k]) for k in ("check_updates", "notify") if k in s}
    cur = load_settings()
    cur.update(keep)
    with open(SETTINGS, "w") as f:
        json.dump({k: cur[k] for k in ("check_updates", "notify")}, f, indent=1)


def load_updates():
    try:
        with open(UPDATES) as f:
            return json.load(f)
    except Exception:
        return {"checked_at": None, "library": [], "notified": []}


def notify(title, text):
    platform().notify(title, text)


_check_lock = threading.Lock()


def check_updates(manual=False):
    """Compares installed collections with the newest releases. Never downloads anything."""
    if not _check_lock.acquire(blocking=False):
        return load_updates()
    try:
        if not online():
            return load_updates()
        cat = load_catalog()
        sel = load_selection(cat)
        folders = {i["folder"] for i in cat["items"]}
        for f in folders:
            listing(f, refresh=True)
        found = []
        for item in cat["items"]:
            files, _ = installed_files(item)
            if not files:
                continue
            inst = os.path.basename(files[-1])
            latest = latest_available(item)
            if latest and latest["file"] > inst and latest["file"] != inst:
                found.append({"id": item["id"], "title": item["title"], "installed": inst, "latest": latest["file"],
                              "bytes": latest["size"], "selected": item["id"] in sel})
        prev = load_updates()
        state = {"checked_at": time.time(), "library": found, "notified": prev.get("notified", [])}
        new = [u for u in found if u["latest"] not in state["notified"]]
        if new and load_settings().get("notify"):
            names = ", ".join(u["title"] for u in new[:3]) + ("…" if len(new) > 3 else "")
            notify("LocalLLM: library updates", f"{len(new)} new: {names}. Open the control panel to review.")
            state["notified"] = sorted(set(state["notified"]) | {u["latest"] for u in new})
        with open(UPDATES, "w") as f:
            json.dump(state, f, indent=1)
        return state
    finally:
        _check_lock.release()


def update_checker_loop():
    time.sleep(20)
    while True:
        try:
            st = load_settings()
            last = load_updates().get("checked_at") or 0
            if st.get("check_updates") and time.time() - last > CHECK_EVERY and online():
                check_updates()
        except Exception:
            pass
        time.sleep(1800)


# ---------------------------------------------------------------- software library
MANAGE = os.path.join(HERE, "software", "manage.py")
_share = {"proc": None}


def software_state():
    p = subprocess.run([sys.executable, MANAGE, "status"], capture_output=True, text=True, env=ENV, timeout=120)
    try:
        st = json.loads(p.stdout)
    except Exception:
        st = {"categories": [], "items": [], "error": (p.stderr or p.stdout)[-500:]}
    proc = _share["proc"]
    st["sharing"] = bool(proc and proc.poll() is None)
    st["share_url"] = f"http://{platform().local_hostname()}:8091/"
    st["busy"] = running("software")
    return st


def set_sharing(on):
    proc = _share["proc"]
    if on and not (proc and proc.poll() is None):
        log = open(os.path.join(LOGS, "software-share.log"), "a")
        _share["proc"] = subprocess.Popen(["bash", os.path.join(HERE, "software", "serve.sh")], stdout=log, stderr=log,
                                          stdin=subprocess.DEVNULL, start_new_session=True, env=ENV)
    elif not on and proc and proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
        _share["proc"] = None


# ---------------------------------------------------------------- status
def require_coding():
    if COMPONENTS and not components.load()["coding"]:
        raise components.ComponentError("Coding is disabled. Enable it in Setup first.")


def terminal_observation(requested):
    # Match complete records only; never display log text or contact WebUI here.
    path = os.path.join(core_paths.LOGS, "terminal-check")
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return "unknown"
        with open(path, "rb") as record:
            raw = record.read(64)
    except OSError:
        return "unknown"
    outcomes = {
        b"off:pending": "pending",
        b"on:pending": "pending",
        b"off:absent": "absent",
        b"off:disabled": "disabled",
        b"on:absent": "absent (pending)",
        b"on:disabled": "disabled (pending)",
        b"on:verified sandbox": "verified sandbox",
    }
    if raw not in outcomes:
        return "unknown"
    changed = requested != raw.startswith(b"on:")
    return outcomes[raw] + " at last recorded check" + ("; choice now different" if changed else "")


def component_state():
    from core.platform.linux import AUTOSTART

    choices = components.load()
    actions = {
        "coding": ("Run Apps and AI models for sandbox prerequisites, then coding setup. "
                   "External Ollama must provide the configured coder model." if choices["coding"] else
                   "Setup and launches blocked."),
        "terminal": (("If bubblewrap is missing, run Apps and AI models first. " if choices["terminal"] else "")
                     + "Run Start services and check Activity for the result."),
        "desktop": ("Run setup, then sign in again to check tray autostart." if choices["desktop"] else
                    "Restart to skip automatic launch. Existing autostart entries are kept."),
    }
    if choices["desktop"] and core_paths.STATE != core_paths.ROOT:
        actions["desktop"] = ("Saved choices in custom LOCALLLM_STATE skip launcher and autostart "
                              "registration. Run panel.sh manually from the same shell.")
    coding = "blocked"
    if choices["coding"]:
        coding = "OpenCode executable found" if which("opencode") else "OpenCode executable not found"
    observed = {
        "coding": coding,
        "desktop": "autostart file present" if os.path.isfile(AUTOSTART) else "autostart file absent",
        "terminal": terminal_observation(choices["terminal"]),
    }
    return {key: {"requested": value, "observed": observed[key], "next_action": actions[key]}
            for key, value in choices.items()}


def save_components(body):
    try:
        choices = components.validate(body)
        if choices.keys() != body.keys():
            raise components.ComponentError("Provide coding, terminal and desktop together.")
    except components.ComponentError as exc:
        return 400, {"error": str(exc)}
    with JOBS_LOCK:
        if any(j.status in ("running", "stopping") for j in JOBS):
            return 409, {"error": "Wait for active tasks to finish before saving."}
        components.save(choices)
        return 200, component_state()


def status():
    terminals = []
    launchers = [] if COMPONENTS else glob.glob(os.path.join(HOME, ".open-webui", "*", "start.sh"))
    for start in launchers:
        try:
            body = open(start).read()
        except Exception:
            continue
        terminals.append("disabled" if "AI terminal disabled" in body else
                         "sandboxed" if ("sandbox-exec" in body or "bwrap" in body) else "unsandboxed")
    terminal = terminals[0] if len(set(terminals)) == 1 else ("mixed" if terminals else "none")
    sandbox = None
    try:
        tail = open(os.path.join(LOGS, "configure.log")).read()[-6000:]
        for line in reversed(tail.splitlines()):
            if "sandbox checks passed" in line:
                sandbox = "passed"; break
            if "sandbox check(s) failed" in line:
                sandbox = "failed"; break
    except Exception:
        pass
    tags = http_json("http://127.0.0.1:11434/api/tags") or {}
    have = {m["name"] for m in tags.get("models", [])}
    rec_have = sum(1 for m in core_hardware.recommended() if m["name"] in have or m["name"] + ":latest" in have)
    zims = glob.glob(os.path.join(LIB, "*.zim"))
    docs = [f for f in glob.glob(os.path.join(HERE, "documents", "**", "*"), recursive=True) if os.path.isfile(f)]
    du = shutil.disk_usage(HERE)
    return {
        "brew": bool(which("brew")),
        "uv": bool(which("uv")),
        "ollama_app": bool(ollama.external_model()) or platform().ollama_installed(),
        "ollama_running": http_ok("http://127.0.0.1:11434/api/version"),
        "models": {"recommended": len(core_hardware.recommended()), "installed": rec_have, "total": len(have)},
        "kiwix_serve": bool(platform().kiwix_serve()),
        "library_running": http_ok("http://127.0.0.1:8090/"),
        "library_count": len(zims),
        "library_bytes": sum(os.path.getsize(z) for z in zims),
        "chat_running": http_ok("http://127.0.0.1:3000/health"),
        "opencode": bool(which("opencode")),
        "terminal": "unknown" if COMPONENTS else terminal,
        "terminals": terminals,
        "sandbox": sandbox,
        "documents": len(docs),
        "monthly_sync": platform().monthly_scheduled(),
        "disk_free": du.free, "disk_total": du.total,
        "online": online(),
        "jobs": [j.summary() for j in JOBS if j.status in ("running", "stopping")],
        "updates": len([u for u in load_updates().get("library", []) if os.path.exists(os.path.join(LIB, u["installed"]))]),
        "updates_checked": load_updates().get("checked_at"),
        "settings": load_settings(),
    }


def models():
    tags = http_json("http://127.0.0.1:11434/api/tags") or {}
    inst = [{"name": m["name"], "bytes": m.get("size", 0), "modified": m.get("modified_at", "")} for m in tags.get("models", [])]
    names = {m["name"] for m in inst}
    rec = [dict(m, installed=(m["name"] in names or m["name"] + ":latest" in names)) for m in core_hardware.recommended()]
    return {"external": bool(ollama.external_model()), "ollama_running": bool(tags), "installed": inst, "recommended": rec}


def model_choices():
    """The Models tab's picker: what fits this computer, and the saved set of other computers."""
    from core import card as core_card
    hw = core_hardware.detect()
    roles = [r for r in model_plan.ROLES if r in core_hardware.plan(hw)["roles"]]
    probe = core_card.ollama_models_dir()
    while not os.path.exists(probe):
        probe = os.path.dirname(probe)
    return {
        "this": dict(model_plan.describe(hw, roles), current={r: t for r, t in core_hardware.chosen().items() if r in roles}),
        "computers": [dict(model_plan.describe(model_plan.computer(cid)), id=cid, label=name) for cid, name in model_plan.PRESETS],
        "saved": {cid: dict(model_plan.describe(model_plan.computer(cid)), id=cid, label=model_plan.label(cid), pick=pick)
                  for cid, pick in model_plan.load().items()},
        "always": [{"name": t[0], "gb": core_hardware.APPROX_GB[t[0]]} for t in core_hardware.ALWAYS.values()],
        "disk_free": shutil.disk_usage(probe).free,
    }


def apply_model_choice(body):
    """Saves the set of computers, then downloads in the background. this: null leaves this computer alone."""
    this = body.get("this")
    args = ["--drive-only"]
    if this is not None:
        hw = core_hardware.detect()
        roles = [r for r in model_plan.ROLES if r in core_hardware.plan(hw)["roles"]]
        args = [a for role, tag in model_plan.check_pick(hw, this, roles).items() for a in (f"--{role}", tag)]
    computers = model_plan.save(body.get("computers"))
    if this is None and not computers:
        return 200, {"job": None}
    j, new = start_job("models", "Download the chosen models", core("models", "get", *args))
    return (200 if new else 409), {"job": j.id, "error": None if new else "Saved, but a model download is already running. Try again when it finishes."}


DOCS_DIR = core_paths.DOCS
DOC_TYPES = {".pdf": "application/pdf", ".txt": "text/plain", ".md": "text/plain", ".png": "image/png",
             ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


def documents():
    root = DOCS_DIR
    out = []
    for f in sorted(glob.glob(os.path.join(root, "**", "*"), recursive=True)):
        if os.path.isfile(f) and not os.path.basename(f).startswith(".") and not f.endswith(".part"):
            rel = os.path.relpath(f, root)
            out.append({"folder": os.path.dirname(rel) or "(top)", "name": os.path.basename(rel), "rel": rel,
                        "bytes": os.path.getsize(f)})
    return out


def doc_path(rel):
    """Real path of a file inside documents/, or None (no escaping the folder)."""
    root = os.path.realpath(DOCS_DIR)
    p = os.path.realpath(os.path.join(root, rel))
    return p if p.startswith(root + os.sep) and os.path.isfile(p) else None


# ---------------------------------------------------------------- boot card
CARD_OUT = os.path.join(HERE, "bootcard", "out")


def latest_card_image():
    imgs = sorted(glob.glob(os.path.join(CARD_OUT, "LocalLLM-bootcard-*.img.gz")), key=os.path.getmtime)
    full = [i for i in imgs if "minimal" not in i]
    return (full or imgs or [None])[-1]


def card_state():
    img = latest_card_image()
    vol = platform().find_volume("LOCALLLM")
    lib = sum(os.path.getsize(z) for z in glob.glob(os.path.join(LIB, "*.zim")))
    from core import card as core_card
    mods = core_card.list_models(core_card.ollama_models_dir())
    drives = []
    for v in platform().external_volumes():
        problems, notes = core_card.drive_check(v)
        drives.append(dict(v, problems=problems, notes=notes,
                           has_localllm=os.path.isdir(os.path.join(v["mount"], "LocalLLM"))))
    return {"drives": drives, "need": core_card.space_needed(),
            "image": os.path.basename(img) if img else None,
            "image_bytes": os.path.getsize(img) if img else 0,
            "card": vol, "card_free": shutil.disk_usage(vol).free if vol else None,
            "library_bytes": lib, "models": {k: v["bytes"] for k, v in mods.items()},
            "docker": bool(which("docker")), "os": platform().name}


def _card_build_lines():
    if platform().name == "macos":
        return [f"bash {shq(os.path.join(HERE, 'bootcard', 'build-in-docker.sh'))}", 'echo; read -p "Press Return to close." x']
    return [f"sudo bash {shq(os.path.join(HERE, 'bootcard', 'build-image.sh'))}", 'echo; read -p "Press Return to close." x']


def _card_write_lines():
    img = latest_card_image()
    return [f"bash {shq(os.path.join(HERE, 'core', 'run.sh'))} make-card --image {shq(img or '')}",
            'echo; read -p "Press Return to close." x']


# ---------------------------------------------------------------- actions
ACTIONS = {
    "setup":     ("Install apps and models", lambda: core("setup", "--skip-coding"), None),
    "documents": ("Get reference documents", lambda: [sys.executable, "-c",
                  "import subprocess,sys; c=[sys.executable, sys.argv[1]]; "
                  "sys.exit(subprocess.call(c+['documents']) or subprocess.call(c+['start']))", CLI], None),
    "coding":    ("Set up offline coding + sandbox", lambda: core("coding-setup"), None),
    "start":     ("Start chat and library", lambda: core("start"), None),
    "stop":      ("Stop chat and library", lambda: core("stop"), None),
    "sandbox":   ("Sandbox self-test", lambda: core("sandbox-check"), None),
    "sync_on":   ("Turn on monthly updates", lambda: core("schedule", "on"), None),
    "sync_off":  ("Turn off monthly updates", lambda: core("schedule", "off"), None),
    "open_docs": ("Open documents folder", lambda: core("open", "documents"), None),
    "open_workspace": ("Open workspace folder", lambda: core("open", "workspace"), None),
    "offline_terminal": ("Open a terminal for offline installs", lambda: core("terminal"), None),
    "everything": ("Run full setup", lambda: core("full-setup"), None),
    "card_update": ("Update the card's library, documents, software and models", lambda: core("card-update"), None),
}


# ---------------------------------------------------------------- HTTP
def deployment_status():
    name = compose.selected_model()
    try:
        tags = compose.provider_tags()
        provider = True
    except (ollama.ExternalError, ValueError):
        tags, provider = set(), False
    chat = bool(name and ollama.has_tag(name, tags))
    embedding = ollama.has_tag("nomic-embed-text", tags)
    files = {os.path.basename(f)[:-4] for f in core_library.zims()
             if os.path.isfile(f) and not os.path.islink(f)}
    books = compose.catalog_books() if files else set()
    partial = 0
    for path in glob.glob(os.path.join(LIB, "*.zim.part")):
        try:
            partial += os.lstat(path).st_size
        except FileNotFoundError:
            pass  # The worker just promoted this file to a complete ZIM.
    return dict(provider=provider, external=compose.external(), selected=name, chat=chat,
                embedding=embedding, assistant=chat and embedding and webui.assistant_ready(name),
                models=sorted(t for t in tags if t.split(":")[0] != "nomic-embed-text"),
                library=bool(files and files == books), files=len(files), served=len(books), partial_bytes=partial,
                chat_url=f"http://localhost:{core_paths.CHAT_PORT}", library_url=compose.public_library_url())


def deployment_library():
    cat = load_catalog()
    selected = load_selection(cat)
    for item in cat["items"]:
        files, parts = installed_files(item)
        item.update(selected=item["id"] in selected, installed=bool(files), partial=bool(parts))
    return cat


DEPLOYMENT_LOCK = threading.Lock()


def deployment_action(path, body):
    if path not in ("/api/models/select", "/api/models/pull", "/api/library/selection", "/api/library/download"):
        return 403, {"error": "Docker Compose owns service lifecycle; unsupported action"}
    if path == "/api/models/pull" and compose.external():
        return 403, {"error": "External Ollama is read-only"}
    if not isinstance(body, dict):
        return 400, {"error": "Expected a JSON object"}
    with DEPLOYMENT_LOCK:
        if any(j.status in ("running", "stopping") for j in JOBS):
            return 409, {"error": "Wait for the running job to finish"}
        if path.startswith("/api/models/"):
            try:
                name = compose.validate_model(body.get("name"))
                if path.endswith("/select"):
                    compose.check_models(name)
            except (ValueError, ollama.ExternalError) as e:
                return 400, {"error": str(e)}
            flag = "--pull" if path.endswith("/pull") else "--select"
            argv = [sys.executable, "-u", os.path.join(HERE, "configure-webui.py"), flag, name]
            job, _ = start_job("models", "Configure Offline Assistant", argv)
        else:
            save_only = path.endswith("/selection")
            ids = body.get("selected" if save_only else "ids")
            cat = load_catalog()
            known = {i["id"] for i in cat["items"]}
            if (not isinstance(ids, list) or (not ids and not save_only)
                    or any(not isinstance(i, str) or i not in known for i in ids)):
                return 400, {"error": "Choose valid collections"}
            save_selection(cat, ids)
            if save_only:
                return 200, {"ok": True}
            job, _ = start_job("library", "Download collections", core("library", "--items-file", SELECTION_TXT))
        return 200, {"job": job.id}


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "LocalLLMPanel/1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "text" in ctype or "json" in ctype else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def _send_doc(self, rel):
        p = doc_path(rel)
        if not p:
            return self._send(404, {"error": "not found"})
        ext = os.path.splitext(p)[1].lower()
        ctype = DOC_TYPES.get(ext, "application/octet-stream")
        size = os.path.getsize(p)
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype == "text/plain" else ""))
        self.send_header("Content-Length", str(size))
        name = urllib.parse.quote(os.path.basename(p))
        # anything that isn't a PDF/text/picture downloads instead of opening (never runs as a web page here)
        disp = "inline" if ext in DOC_TYPES else "attachment"
        self.send_header("Content-Disposition", f"{disp}; filename*=UTF-8''{name}")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, max-age=300")
        self.end_headers()
        with open(p, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _host_ok(self):
        return self.headers.get("Host", "") in ALLOWED_HOSTS

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path in ("/", "/index.html"):
                template = "compose.html" if compose.enabled() else "index.html"
                with open(os.path.join(PANEL, template)) as f:
                    html = f.read().replace("__TOKEN__", TOKEN)
                html = html.replace("__COMPONENTS__", json.dumps(COMPONENTS))
                return self._send(200, html, "text/html")
            if u.path == "/api/ping":
                return self._send(200, {"ok": True})
            if compose.enabled() and not re.fullmatch(r"/api/jobs(?:/[0-9a-f]{8})?", u.path):
                if u.path == "/api/status":
                    return self._send(200, deployment_status())
                if u.path == "/api/library":
                    return self._send(200, deployment_library())
                return self._send(403, {"error": "Unsupported in Compose"})
            if COMPONENTS and u.path == "/api/components":
                if not secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN):
                    return self._send(403, {"error": "bad token"})
                return self._send(200, component_state())
            if u.path == "/api/status":
                return self._send(200, status())
            if u.path == "/api/library":
                return self._send(200, library_state(refresh="refresh" in q))
            if u.path == "/api/models":
                return self._send(200, models())
            if u.path == "/api/models/choices":
                return self._send(200, model_choices())
            if u.path == "/api/models/computer":
                cid = urllib.parse.parse_qs(u.query).get("id", [""])[0]
                hw = model_plan.computer(cid)
                return self._send(200, dict(model_plan.describe(hw), id=cid, label=model_plan.label(cid)))
            if u.path == "/api/card":
                return self._send(200, card_state())
            if u.path == "/api/software":
                return self._send(200, software_state())
            if u.path == "/api/updates":
                return self._send(200, load_updates())
            if u.path == "/api/settings":
                return self._send(200, load_settings())
            if u.path == "/api/folders":
                return self._send(200, folders_state())
            if u.path == "/api/documents":
                return self._send(200, documents())
            if u.path.startswith("/docs/"):
                return self._send_doc(urllib.parse.unquote(u.path[len("/docs/"):]))
            if u.path == "/api/jobs":
                return self._send(200, [j.summary() for j in reversed(JOBS)])
            m = re.match(r"^/api/jobs/([0-9a-f]{8})$", u.path)
            if m:
                j = next((j for j in JOBS if j.id == m.group(1)), None)
                if not j:
                    return self._send(404, {"error": "no such job"})
                since = int(q.get("since", ["0"])[0])
                return self._send(200, dict(j.summary(), lines=j.lines[since:], next=len(j.lines)))
            return self._send(404, {"error": "not found"})
        except Exception as e:
            return self._send(500, {"error": str(e)})

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        origin = self.headers.get("Origin")
        if compose.enabled() and origin is not None and origin != "http://" + self.headers["Host"]:
            return self._send(403, {"error": "bad origin"})
        if origin and urllib.parse.urlparse(origin).netloc not in ALLOWED_HOSTS:
            return self._send(403, {"error": "bad origin"})
        if not secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN):
            return self._send(403, {"error": "bad token"})
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
            if compose.enabled() and not 0 <= n <= 65536:
                return self._send(400, {"error": "Invalid body size"})
            if COMPONENTS and self.path == "/api/components":
                if not 0 < n <= 4096:
                    return self._send(400, {"error": "Invalid component selection size"})
                body = json.loads(self.rfile.read(n), object_pairs_hook=components._unique_keys)
            else:
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except Exception:
            return self._send(400, {"error": "bad json"})
        path = self.path
        try:
            if compose.enabled():
                return self._send(*deployment_action(path, body))
            if COMPONENTS and path == "/api/components":
                return self._send(*save_components(body))
            if path == "/api/run":
                a = ACTIONS.get(body.get("action"))
                if not a:
                    return self._send(400, {"error": "unknown action"})
                title, argv, env = a
                j, new = start_job(body["action"], title, argv(), env)
                return self._send(200, {"job": j.id, "new": new})
            if path == "/api/library/selection":
                save_selection(load_catalog(), body.get("selected", []))
                return self._send(200, {"ok": True})
            if path == "/api/library/download":
                j, err = download(body.get("ids", []), force=bool(body.get("force")))
                return self._send(200 if j else 400, {"job": j.id if j else None, "error": err})
            if path == "/api/library/remove":
                return self._send(200, {"removed": remove(set(body.get("ids", [])))})
            if path == "/api/library/stop":
                for j in JOBS:
                    if j.key == "library":
                        j.stop()
                core_library.stop_download()
                return self._send(200, {"ok": True})
            if path in ("/api/software/download", "/api/software/remove", "/api/software/install"):
                ids = [i for i in body.get("ids", []) if re.fullmatch(r"[a-z0-9-]{1,40}", i)]
                if not ids:
                    return self._send(400, {"error": "Nothing selected"})
                verb = path.rsplit("/", 1)[1]
                cmd = {"download": "fetch", "remove": "remove", "install": "install"}[verb]
                title = {"download": "Download", "remove": "Remove", "install": "Install"}[verb]
                j, new = start_job("software", f"{title} software: {', '.join(ids) if len(ids) < 4 else str(len(ids)) + ' bundles'}",
                                   [sys.executable, MANAGE, cmd, *ids])
                return self._send(200 if new else 409, {"job": j.id, "error": None if new else "Another software task is running"})
            if path == "/api/drives/copy":
                mount = body.get("mount", "")
                if mount not in {v["mount"] for v in platform().external_volumes()}:
                    return self._send(400, {"error": "That drive isn't connected anymore."})
                j, new = start_job("card", f"Copy everything onto {os.path.basename(mount)}", core("copy-to-drive", mount))
                return self._send(200 if new else 409, {"job": j.id, "error": None if new else "A copy is already running"})
            if path == "/api/drives/erase":
                platform().open_terminal([f"bash {shq(os.path.join(HERE, 'core', 'run.sh'))} erase-drive",
                                          'echo; read -p "Press Return to close." x'], title="Erase a drive")
                return self._send(200, {"ok": True})
            if path in ("/api/card/build", "/api/card/write"):
                if path.endswith("write") and not latest_card_image():
                    return self._send(400, {"error": "Build the system image first (step 1)."})
                platform().open_terminal(_card_build_lines() if path.endswith("build") else _card_write_lines(),
                                         title="LocalLLM card")
                return self._send(200, {"ok": True})
            if path == "/api/software/share":
                set_sharing(bool(body.get("on")))
                return self._send(200, {"sharing": bool(body.get("on"))})
            if path == "/api/updates/check":
                if not online():
                    return self._send(400, {"error": "You're offline; updates can only be checked online."})
                return self._send(200, check_updates(manual=True))
            if path == "/api/settings":
                if "auto_update" in body:
                    on = bool(body["auto_update"])
                    if on and not platform().monthly_scheduled():
                        platform().schedule_monthly()
                    if not on and platform().monthly_scheduled():
                        platform().unschedule_monthly()
                save_settings(body)
                return self._send(200, load_settings())
            if path == "/api/folders/add":
                chosen = body.get("path") or pick_folder()
                if not chosen:
                    return self._send(200, {"cancelled": True})
                chosen = os.path.realpath(chosen)
                why = folder_refusal(chosen)
                if why:
                    return self._send(400, {"error": why})
                folders = read_folders()
                if chosen not in folders:
                    write_folders(folders + [chosen])
                j, _ = start_job("start", "Apply folder access", core("start"), rerun=True)
                return self._send(200, {"path": chosen, "job": j.id})
            if path == "/api/folders/remove":
                target = body.get("path", "")
                write_folders([f for f in read_folders() if f != target])
                j, _ = start_job("start", "Apply folder access", core("start"), rerun=True)
                return self._send(200, {"job": j.id})
            if path == "/api/folders/code":
                with JOBS_LOCK:
                    require_coding()
                    target = body.get("path") or WORKSPACE
                    if target != WORKSPACE and target not in read_folders():
                        return self._send(400, {"error": "Add the folder first"})
                    open_coding_agent(target)
                return self._send(200, {"ok": True})
            if path in ("/api/models/pull", "/api/models/remove", "/api/models/choose") and ollama.external_model():
                return self._send(403, {"error": "Models are read-only with external Ollama."})
            if path == "/api/models/choose":
                return self._send(*apply_model_choice(body))
            if path == "/api/models/pull":
                name = body.get("name", "")
                if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", name):
                    return self._send(400, {"error": "bad model name"})
                j, _ = start_job(f"pull:{name}", f"Download model {name}", ["ollama", "pull", name])
                return self._send(200, {"job": j.id})
            if path == "/api/models/remove":
                name = body.get("name", "")
                if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", name):
                    return self._send(400, {"error": "bad model name"})
                p = subprocess.run(["ollama", "rm", name], capture_output=True, text=True, env=ENV)
                return self._send(200 if p.returncode == 0 else 400, {"output": (p.stdout + p.stderr).strip()})
            m = re.match(r"^/api/jobs/([0-9a-f]{8})/stop$", path)
            if m:
                for j in JOBS:
                    if j.id == m.group(1):
                        j.stop()
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})
        except model_plan.PlanError as exc:
            return self._send(400, {"error": str(exc)})
        except components.ComponentError as exc:
            return self._send(403, {"error": str(exc)})
        except Exception as e:
            return self._send(500, {"error": str(e)})


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    if not compose.enabled():
        threading.Thread(target=update_checker_loop, daemon=True).start()
    srv = Server(("0.0.0.0", 8899) if compose.enabled() else ("127.0.0.1", PORT), Handler)
    print(f"LocalLLM Control Panel on http://127.0.0.1:{PORT}/", flush=True)
    srv.serve_forever()
