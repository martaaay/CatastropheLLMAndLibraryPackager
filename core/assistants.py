"""Online AI assistants that can help set up this computer: Claude, ChatGPT's Codex, Gemini and Grok.

They need the internet and an account, so they are for setting things up (a boot drive on a new PC,
for example), not for use once the internet is gone. Each is installed by its maker's own installer
into the home folder, only when someone asks. Unlike the offline coding agent they are not sandboxed:
they run as you, and ask before changing things unless told otherwise."""
import os
import shutil
import subprocess
import tempfile

from . import paths
from .util import env, online, say

ASSISTANTS = {
    "claude": {"name": "Claude", "app": "Claude Code", "maker": "Anthropic", "bin": "claude",
               "installer": "https://claude.ai/install.sh", "shell": "bash",
               "account": "a Claude subscription or an Anthropic API key"},
    "openai": {"name": "ChatGPT", "app": "Codex", "maker": "OpenAI", "bin": "codex",
               "installer": "https://chatgpt.com/codex/install.sh", "shell": "sh",
               "account": "a ChatGPT plan that includes Codex, or an OpenAI API key",
               "other_device": "codex login --device-auth"},
    "gemini": {"name": "Gemini", "app": "Antigravity", "maker": "Google", "bin": "agy",
               "installer": "https://antigravity.google/cli/install.sh", "shell": "bash",
               "account": "a Google account"},
    "grok": {"name": "Grok", "app": "Grok Build", "maker": "xAI", "bin": "grok",
             "installer": "https://x.ai/cli/unified/install.sh", "shell": "bash",
             "account": "a Grok account with access to Grok Build, or an xAI API key",
             "other_device": "grok login --device-auth"},
}
FIRST_MESSAGE = "Read AGENTS.md, then help me set up this computer."


def _path():
    return os.pathsep.join([os.path.join(paths.HOME, ".local", "bin"), env()["PATH"]])


def find(aid):
    return shutil.which(ASSISTANTS[aid]["bin"], path=_path())


def state():
    """For the control panel."""
    return [{"id": i, "installed": bool(find(i)), **{k: a[k] for k in ("name", "app", "maker", "account")}}
            for i, a in ASSISTANTS.items()]


def install(aid):
    """Runs the maker's installer. Downloads it completely first, so a dropped connection can't run half of it."""
    a = ASSISTANTS[aid]
    if not online():
        say(f"!! {a['app']} needs the internet, and this computer looks offline. Connect to a network first.")
        return 1
    say(f"Installing {a['app']} from {a['maker']} ({a['installer']})")
    child = env({"PATH": _path()})
    with tempfile.TemporaryDirectory() as tmp:
        script = os.path.join(tmp, "install.sh")
        rc = subprocess.call(["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--retry", "2",
                              "--max-time", "120", "-o", script, a["installer"]], env=child)
        if rc == 0:
            with open(script, "rb") as f:
                if f.read(2) != b"#!":   # e.g. a hotel Wi-Fi sign-in page
                    say("!! That wasn't an installer. If this network has a sign-in page, open it in a browser first.")
                    return 1
            rc = subprocess.call([a["shell"], script], env=child, cwd=paths.HOME)
    if rc != 0 or not find(aid):
        say(f"!! {a['app']} didn't install. Try again, or see {a['maker']}'s website.")
        return 1
    return 0


def start(aid):
    """Installs it if needed, then runs it in the LocalLLM folder. Replaces this process."""
    a = ASSISTANTS[aid]
    if not find(aid) and install(aid) != 0:
        return 1
    say("")
    say(f"Starting {a['app']}. Sign in with {a['account']}.")
    if a.get("other_device"):
        say(f"To sign in from your phone or another computer, quit and run: {a['other_device']}")
    say("It can read your files and run commands as you, so read what it asks before you approve it.")
    say(f"To begin, type:  {FIRST_MESSAGE}")
    say("")
    os.chdir(paths.ROOT)
    os.execve(find(aid), [a["bin"]], env({"PATH": _path()}))


def open_window(aid):
    from .platform import current
    from .terminal import _shq
    a = ASSISTANTS[aid]
    run = f"bash {_shq(os.path.join(paths.ROOT, 'core', 'run.sh'))} assistant {aid}"
    current().open_terminal([run, 'echo; read -p "Press Return to close." x'], title=a["app"])


def cli(args):
    """assistant | assistant NAME [--install-only]"""
    if os.environ.get("LOCALLLM_COMPOSE") == "1":
        say("!! Not available in Docker.")
        return 1
    if not args:
        for s in state():
            say(f"  {s['id']:<8} {s['app']} ({s['maker']}){'  installed' if s['installed'] else ''}")
        say("Install and start one:  bash core/run.sh assistant claude")
        return 0
    if args[0] not in ASSISTANTS:
        say(f"!! Choose one of: {', '.join(ASSISTANTS)}")
        return 2
    return install(args[0]) if "--install-only" in args else start(args[0])
