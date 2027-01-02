"""Installing: apps + models (setup), the one-command install, and the panel's "full setup"."""
import os
import sys

from . import coding, compose, documents, library, native_webui, ollama, paths, services
from .cli import component_choices
from .platform import current
from .util import capture, disk_free_gb, logged, now, online, run, say, spawn, wait, which

OLLAMA_SETTINGS = {"OLLAMA_CONTEXT_LENGTH": 65536,   # coding agents need a long context
                   "OLLAMA_KEEP_ALIVE": "30m"}       # keep models loaded 30 min

def pull_models():
    """Pulls the models that fit this computer (core/hardware.py) and records the choice in models.json."""
    if ollama.external_model():
        return
    from . import hardware
    p = hardware.plan()
    hw = p["hw"]
    say(f"--- this computer: {hw['gpu'] or 'no GPU'} ({hw['gpu_gb']} GB usable GPU memory, {hw['ram_gb']} GB RAM)"
        f" -> {p['tier']} models")
    got = {}
    picked = hardware.picked_models(hw)
    for role, tags in p["roles"].items():
        for t in dict.fromkeys(([picked[role]] if role in picked else []) + tags):
            say(f"--- pulling {t}  ({hardware.ROLE_LABELS[role]})")
            if run(["ollama", "pull", t]) == 0:
                got[role] = t
                break
            say(f"   {t} not available, trying next option")
        else:
            say(f"!! none of: {'|'.join(tags)}  (check https://ollama.com/library)")
    hardware.save(got, p, picked=bool(picked) and all(got.get(r) == t for r, t in picked.items()))
    run(["ollama", "list"])


def webui_prefetch(uvx, platform, in_compose):
    if native_webui.native_linux(platform, in_compose):
        return [*native_webui.interpreter(uvx, True), "-c",
                "from importlib.metadata import version; "
                f"raise SystemExit(version('open-webui') != '{native_webui.VERSION}')"]
    return [uvx, "--python", "3.11", "open-webui@latest", "--help"]


def setup(skip_coding=False):
    """One-time install of the apps and models. Needs internet."""
    choices = component_choices()
    main = ollama.external_model()
    if main:
        ollama.check_external(main)
        say(f"Using external Ollama: {main}")
    paths.ensure_dirs(paths.LOGS, paths.LIB, paths.BIN)
    plat = current()
    with logged("setup.log"):
        say(f"=== setup started {now()} ===")
        if not plat.install_prerequisites():
            say("!! Couldn't install the apps this needs (see above).")
            return 1
        if not main:
            plat.configure_ollama(OLLAMA_SETTINGS)
            plat.restart_ollama()
            say("Waiting for Ollama...")
            wait(services.ollama_up, 60, every=2)
            pull_models()
        # Pre-fetch the chat app so it works offline later
        command = webui_prefetch(which("uvx") or "uvx", sys.platform, compose.enabled())
        rc, _ = capture(command, timeout=1800)
        say("Open WebUI cached." if rc == 0 else "!! Open WebUI pre-fetch failed")
        if choices["desktop"]:
            say("--- Menu bar app")
            if not plat.build_tray_app():
                say("!! menu bar app not built (see logs/menubar-build.log); everything else still works")
        if not skip_coding and _coding_enabled():
            if coding.setup_coding() != 0:
                say("!! offline coding setup had problems; see logs/setup-coding.log")
        say(f"=== setup finished {now()} ===")
    return 0


def _coding_enabled():
    return component_choices()["coding"] and not os.environ.get("LOCALLLM_SKIP_CODING")


def setup_tools_or_chat() -> int:
    """Both full installers must start chat after downloading the reference documents."""
    return coding.setup_coding() if _coding_enabled() else services.start()


def _step(t):
    say(f"\n================ {t} ================")


def install(no_library=False):
    """ONE COMMAND TO SET UP EVERYTHING (run while online; safe to re-run)."""
    component_choices()
    paths.ensure_dirs()
    if not online("https://www.apple.com", 5) and not online():
        say("!! No internet connection. The one-time setup needs it.")
        return 1
    free = disk_free_gb(paths.ROOT)
    say(f"Setting up in {paths.ROOT}  (free disk: {free} GB)")
    if not no_library and free < 450:
        say("!! The full library needs ~350 GB plus room for updates. Consider: bash install.sh --no-library, "
            "or choose fewer collections in the control panel's Library tab")

    _step("1/5  Apps and AI models (~60 GB)")
    if setup(skip_coding=True) != 0:
        say("!! setup had a problem (see logs/setup.log)")
        say("   Fix it and run 'bash install.sh' again; finished steps are skipped quickly.")
        return 1
    _step("2/5  Reference documents (Where There Is No Doctor, Army manuals)")
    documents.get_documents()
    _step("3/5  Start chat and load documents")
    if setup_tools_or_chat() != 0:
        if not _coding_enabled():
            say("!! Could not start chat.")
            return 1
        say("!! offline coding setup had problems; see logs/setup-coding.log (continuing)")
    _step("4/5  Offline library")
    if no_library:
        say("Skipped (--no-library). Download later with: bash sync.sh  (or the control panel's Library tab)")
    elif library.downloading():
        say("Already downloading. Check progress: bash status.sh")
    else:
        # sync = download anything new/missing, update models, then reload the library server
        spawn([sys.executable, paths.CLI, "sync"], "sync-background.log")
        say("Started in the background (can take a day or more; the computer stays awake while it runs).")
        say("Check progress any time: bash status.sh   (finished collections appear in the library automatically)")
    _step("5/5  Updates")
    say("The control panel checks for library updates daily and shows a badge (nothing downloads by itself).")
    say("Automatic monthly downloads are OFF; turn them on in the control panel (Overview > Updates) if you want them.")
    say("\n================ Done ================")
    say(f"Chat:        {services.CHAT_URL}   (start it later with: bash start.sh)")
    say(f"Library:     {services.LIBRARY_URL}   (or the 'Offline Library' link in the chat)")
    if _coding_enabled():
        say("Coding:      bash code.sh            (sandboxed coding agent in workspace/)")
    say("Check it:    see TESTING.md (turn Wi-Fi off and try each step)")
    return 0


def full_setup():
    """The control panel's "Run full setup": everything, with the library download in the foreground."""
    if setup(skip_coding=True) != 0:
        return 1
    documents.get_documents()
    if setup_tools_or_chat() != 0:
        return 1
    library.download(reload=True)
    return 0
