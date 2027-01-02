"""Makes a clean copy of this setup to give to someone: LocalLLM-share.zip on the Desktop.
Leaves out everything personal or huge: chat history and its secret key, library, documents,
workspace, logs, library choices, settings, downloaded tools and software."""
import fnmatch
import os
import re
import zipfile

from . import paths
from .util import human, say

COMPOSE_MARKERS = {"webui", "state", "models", "library", "documents", "software"}
EXCLUDE_DIRS = {"data", "webui", "state", "models", "library", "documents", "webui-data", "webui-static",
                "logs", "workspace", "bin", "__pycache__",
                "LocalLLM.app", ".git", "backup-before-core-refactor"}
EXCLUDE_SOFTWARE = {"brew-cache", "python", "npm", "web", "node", "pi", "arduino", "vscode", "ubuntu", "apps"}
EXCLUDE_FILES = [".env", ".webui_secret_key", "library-selection.*", ".DS_Store", "*.zip", "settings.json",
                 ".panel-items.txt", "allowed-folders.txt", "*.pyc", "models.json", "model-plan.json*", "external-ollama.json"]

ALLOWED_FOLDERS_BLANK = """# Extra folders the coding agent may read AND write. The Mac terminal and older
# Ubuntu terminal installations may also use them. The built-in Ubuntu terminal uses workspace/.
# One absolute path per line, e.g. /Users/you/Projects/my-app
"""

START_HERE = """LocalLLM — offline AI (chat + coding) + offline library

Mac (Apple Silicon, 32 GB+ memory recommended)
  1. Move this LocalLLM folder somewhere permanent (e.g. your home folder).
  2. Open Terminal, type "bash " (with a space), drag panel.sh from this folder into the window, press Return.
     (Or double-click "Control Panel.command"; if macOS blocks it, right-click it > Open.)
  3. In the control panel that opens: Setup > Run full setup. Needs internet; can take hours.

Linux (Ubuntu 24.04; an NVIDIA graphics card makes the AI fast)
  1. Move this folder somewhere permanent, open a terminal in it and run:  bash install.sh
     (it asks for your password to install system packages and Ollama)
  2. Afterwards open "LocalLLM Control Panel" from your apps, or run: bash panel.sh

Use the Library tab to choose which collections to download (the full set is ~350 GB).
"""


def private_component_state(name):
    return name in ("components.json", "terminal-state.json") or name.startswith(
        (".components.json.", ".terminal-state.json."))


def _skip(rel):
    parts = rel.split(os.sep)
    if private_component_state(parts[-1]):
        return True
    if parts[0] in EXCLUDE_DIRS or parts[:2] == ["bootcard", "out"]:
        return True
    if parts[0] == "software" and (len(parts) > 2 and parts[1] in EXCLUDE_SOFTWARE or parts[-1] == "manifest.json"):
        return True
    return any(fnmatch.fnmatch(parts[-1], pat) for pat in EXCLUDE_FILES)


def _literal_data_root(assignment):
    assignment = assignment.strip()
    if not assignment.startswith("="):
        raise ValueError
    value = assignment[1:].strip()
    if value.startswith(("'", '"')):
        quoted = re.fullmatch(r'''(['"])(.*?)\1\s*(?:#.*)?''', value)
        if not quoted:
            raise ValueError
        value = quoted.group(2)
    else:
        value = re.split(r"\s+#", value, maxsplit=1)[0]
    if any(c in value for c in "'\"$`\\\0") or value.startswith("~"):
        raise ValueError
    return value


def _data_roots():
    # Protect both locations even when the shell overrides Compose's .env.
    candidates = {os.environ.get("DATA_ROOT") or "data"}
    try:
        env = open(os.path.join(paths.ROOT, ".env"), encoding="utf-8-sig")
    except FileNotFoundError:
        pass
    else:
        with env:
            for line in env:
                key = re.match(r"\s*(?:export\s+)?DATA_ROOT\b", line)
                if not key:
                    continue
                value = _literal_data_root(line[key.end():])
                if value:
                    candidates.add(value)
    return {os.path.realpath(os.path.join(paths.ROOT, path)) for path in candidates}


def make_share(out=None):
    try:
        data_roots = _data_roots()
    except (OSError, ValueError):
        say("Cannot safely create share. Check that .env is readable and set DATA_ROOT "
            "to a literal path without interpolation or escapes.")
        return 1
    out = out or os.path.join(paths.HOME, "Desktop", "LocalLLM-share.zip")
    if os.path.exists(out):
        os.remove(out)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for d, dirs, files in os.walk(paths.ROOT):
            rel_d = os.path.relpath(d, paths.ROOT)
            # Mounted directories identify custom roots even after DATA_ROOT is unset.
            if os.path.realpath(d) in data_roots or (rel_d != "." and COMPOSE_MARKERS.intersection(dirs)):
                dirs.clear()
                continue
            dirs[:] = [x for x in dirs if not os.path.islink(os.path.join(d, x))
                       and not _skip(os.path.normpath(os.path.join(rel_d, x)))]
            for f in files:
                rel = os.path.normpath(os.path.join(rel_d, f))
                full = os.path.join(d, f)
                if _skip(rel) or os.path.islink(full):
                    continue
                info = zipfile.ZipInfo.from_file(full, os.path.join("LocalLLM", rel))
                with open(full, "rb") as fh:
                    z.writestr(info, fh.read(), zipfile.ZIP_DEFLATED)   # keeps the executable bit
        z.writestr("LocalLLM/allowed-folders.txt", ALLOWED_FOLDERS_BLANK)
        z.writestr("LocalLLM/START HERE.txt", START_HERE)
    say(f"Created {out} ({human(os.path.getsize(out))}). Send it to your friend; they open START HERE.txt.")
    return 0
