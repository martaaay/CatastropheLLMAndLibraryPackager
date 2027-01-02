"""Offline coding: the OpenCode agent (sandboxed) and its one-time setup."""
import datetime
import os
import tempfile

from . import ollama, paths, services, software_env
from .cli import component_choices
from .platform import current
from .util import capture, logged, now, online, run, say, wait, which

AGENT_ENV = {"OPENCODE_CONFIG": paths.OPENCODE_CONFIG, "OPENCODE_DISABLE_AUTOUPDATE": "1",
             "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_LSP_DOWNLOAD": "1"}

WORKSPACE_README = """# workspace
The AI terminal in the chat and the coding agent (bash code.sh) can only work inside this folder
(plus any folders you add in the control panel's AI folders tab). Put projects to work on here.
"""


def refusal(project):
    """Why a folder is too broad (or too sensitive) to give the AI, or None if it's fine."""
    real = os.path.realpath(project)
    home, root = paths.HOME, paths.ROOT
    plat = current()
    if real in (os.path.abspath(os.sep), home, root):
        return "That's too broad."
    if real in {os.path.join(home, d) for d in plat.top_level_folders()}:
        return "That's a whole top-level folder."
    for p in plat.protected_folders():
        if real == p or real.startswith(p + os.sep):
            return "System and key folders can't be shared with the AI."
    if root.startswith(real + os.sep):
        return "That folder contains the LocalLLM setup itself."
    if real.startswith(root + os.sep) and not real.startswith(paths.WORKSPACE + os.sep):
        return "Folders inside LocalLLM can't be shared (except inside workspace/)."
    return None


def _agent_env():
    e = dict(AGENT_ENV)
    if software_env.available():
        e.update(software_env.env(offline=paths.sandbox_setting("AGENT_INTERNET") != "yes"))
    return e


def code(project=None):
    """Starts OpenCode on a project, inside the sandbox, using local models. Replaces this process."""
    component_choices("code")
    paths.ensure_dirs(paths.WORKSPACE)
    project = os.path.realpath(project or paths.WORKSPACE)
    if project != paths.WORKSPACE:
        why = refusal(project)
        if why:
            say(f"Refusing to give the AI the folder {project}. {why} Pick a single project folder.")
            return 2
    if not os.path.isdir(project):
        say(f"No such folder: {project}")
        return 2
    opencode = which("opencode")
    if not opencode:
        say("OpenCode isn't installed. Run: bash setup-coding.sh")
        return 1
    if ollama.external_model():
        from .hardware import coder_model
        ollama.check_external(coder_model().split("/", 1)[1])
    elif not services.ollama_up():
        current().start_ollama()
        say("Starting Ollama...")
        wait(services.ollama_up, 20)

    # Safety net: snapshot uncommitted work so any AI change can be undone
    if capture(["git", "-C", project, "rev-parse", "--git-dir"])[0] == 0:
        rc, snap = capture(["git", "-C", project, "stash", "create"])
        snap = snap.strip() if rc == 0 else ""
        if snap:
            ref = "refs/ai-snapshots/" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            capture(["git", "-C", project, "update-ref", ref, snap])
            say(f"Saved your uncommitted changes as {ref}  (restore with: git stash apply {snap})")
    else:
        say(f"Tip: {project} isn't a git repo. To be able to undo AI changes, first run:")
        say(f"     cd \"{project}\" && git init && git add -A && git commit -m 'before AI'")

    fd, prof = tempfile.mkstemp(prefix="localllm-agent")
    os.close(fd)
    plat = current()
    if not plat.make_sandbox_profile("agent", prof, project):
        say("!! Couldn't build the sandbox; not starting the agent.")
        return 1
    os.chdir(project)
    from .hardware import coder_model
    say(f"Starting OpenCode in {project} (sandboxed, local model {coder_model().split('/', 1)[1]})...")
    from .util import env
    argv = plat.sandboxed(prof, [opencode, project], _agent_env())
    os.execvpe(argv[0], argv, env())


def setup_coding():
    """One-time (needs internet): installs the coding tools and proves they work offline."""
    component_choices("coding-setup")
    plat = current()
    from .hardware import coder_model
    external = ollama.external_model()
    linux = plat.name == "linux"
    if linux:
        from .platform import linux_sandbox
        if not linux_sandbox.bwrap():
            say("!! Missing bubblewrap (bwrap). Run bash setup.sh --skip-coding, then bash setup-coding.sh.")
            if external:
                say("Install the coder model separately on your external Ollama server before running bash setup-coding.sh.")
            return 1
    paths.ensure_dirs(paths.LOGS, paths.WORKSPACE)
    if external:
        ollama.check_external(coder_model().split("/", 1)[1])
    with logged("setup-coding.log"):
        say(f"=== offline coding setup {now()} ===")
        if not online("https://opencode.ai", 5):
            say("!! No internet. Run this once while online.")
            return 1
        say("--- 1. OpenCode")
        if not plat.install_opencode():
            say("  !! OpenCode install failed")
            return 1
        say(f"  ✓ {capture([which('opencode'), '--version'])[1].strip().splitlines()[0] if which('opencode') else ''}")
        model = coder_model()
        if not external and model.split("/", 1)[1] not in capture(["ollama", "list"])[1]:
            run(["ollama", "pull", model.split("/", 1)[1]])
        readme = os.path.join(paths.WORKSPACE, "README.md")
        if not os.path.exists(readme):
            with open(readme, "w") as f:
                f.write(WORKSPACE_README)

        say("--- 2. Prime OpenCode, then prove it works with the internet blocked")
        ask = "Reply with exactly one word: READY"
        oc = which("opencode")
        rc, out = capture([oc, "run", "-m", model, ask], extra_env={"OPENCODE_CONFIG": paths.OPENCODE_CONFIG},
                          cwd=paths.WORKSPACE, timeout=300)
        say("  ✓ OpenCode answered (online)" if "READY" in out else
            "  !! OpenCode didn't answer online: " + "\n".join(out.strip().splitlines()[-5:]))
        fd, prof = tempfile.mkstemp(prefix="localllm-agent")
        os.close(fd)
        if plat.make_sandbox_profile("agent", prof, paths.WORKSPACE):
            rc, out = capture(plat.sandboxed(prof, [oc, "run", "-m", model, ask], AGENT_ENV),
                              cwd=paths.WORKSPACE, timeout=300)
        else:
            out = "(couldn't build the sandbox profile)"
        os.remove(prof)
        agent_ready = "READY" in out and (not linux or rc == 0)
        if agent_ready:
            say("  ✓ OpenCode works with the internet blocked (sandboxed)")
        else:
            say("  !! OpenCode did NOT work with the internet blocked. Output:")
            for line in out.strip().splitlines()[-5:]:
                say("     " + line)

        say("--- 3. Start chat (sets up Open Terminal if enabled)")
        chat_status = services.start()
        if linux and chat_status != 0:
            say("!! Chat startup failed.")
            return 1

        say("--- 4. Sandbox self-test")
        if linux:
            if plat.sandbox_check(mode="agent") != 0 or not agent_ready:
                say("!! Agent sandbox verification failed.")
                return 1
        else:
            plat.sandbox_check()
        say(f"=== done. Start coding with: bash {os.path.join(paths.ROOT, 'code.sh')}   (or the chat's terminal if available) ===")
    return 0
