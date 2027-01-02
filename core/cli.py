"""localllm.py <command>  — the scripts (start.sh etc.) and the control panel all call this."""
import argparse
import sys

from . import components
from .ollama import ExternalError


def component_choices(command=None):
    """Check policy before bootstrap, installation or launch; recovery commands stay available."""
    if not sys.platform.startswith("linux") or command in ("stop", "status"):
        return components.validate({})
    choices = components.load()
    if command in ("code", "open-code", "coding-setup") and not choices["coding"]:
        raise components.ComponentError(
            "Coding is disabled. Enable coding in components.json, run bash setup.sh --skip-coding "
            "for sandbox prerequisites, then bash setup-coding.sh. External Ollama must provide the configured coder model.")
    return choices


USAGE = """commands:
  install [--no-library]     set up everything (apps, models, documents, coding, library in background)
  setup [--skip-coding]      apps + AI models
  start [--library-only] [--no-browser]
  stop                       stop chat + library (Ollama keeps running)
  status                     downloads, servers, models
  library [--items-file F] [--reload]   download/update the offline library
  sync                       library + model updates (what the monthly schedule runs)
  documents                  reference PDFs
  coding-setup               offline coding agent + sandbox
  code [FOLDER]              sandboxed coding agent on a folder (default: workspace/)
  sandbox-check [MODE] [ROOT]
  schedule on|off|status     automatic monthly updates
  full-setup                 everything in the foreground (the control panel's "Run full setup")
  models [ID]                models that fit this computer, or another one (nvidia-12, mac-32, cpu-16)
  models get [--main TAG] [--coder TAG] [--drive-only]   download and use them; also those for "support"
  models support [ID...]     the computers a drive should work on (none: back to the default)
  share [OUT.zip]            clean copy for a friend
  terminal                   open a terminal set up for offline installs
  make-card --image IMG [--disk ID] [--data library,documents,software,models] [--models card|chosen|all|none] [--data-gb N]
  card-update [PATH] [--data ...] [--models ...]   refresh an existing card's data
  import-from PATH           copy library/documents/software/models from a card or another copy
  drives                     list connected external drives
  copy-to-drive PATH [--data ...] [--models card|all|none]   copy everything onto a drive (nothing erased)
  erase-drive [--disk ID]    erase a whole external drive as exFAT (works on Mac, Windows, Linux)
  open documents|workspace|library|software|logs
  open-code [FOLDER]         open a terminal window running the coding agent
"""


def main(argv=None):
    ap = argparse.ArgumentParser(prog="localllm", epilog=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command")
    ap.add_argument("args", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd, rest = a.command, a.args

    def has(flag):
        return flag in rest

    def opt(flag):
        return rest[rest.index(flag) + 1] if flag in rest and rest.index(flag) + 1 < len(rest) else None

    try:
        component_choices(cmd)
        if cmd == "install":
            from .setup import install
            return install(no_library=has("--no-library"))
        if cmd == "setup":
            from .setup import setup
            return setup(skip_coding=has("--skip-coding"))
        if cmd == "full-setup":
            from .setup import full_setup
            return full_setup()
        if cmd == "start":
            from .services import start
            return start(library_only=has("--library-only"), open_browser=not has("--no-browser"))
        if cmd == "stop":
            from .services import stop
            return stop()
        if cmd == "status":
            from .services import status
            return status()
        if cmd == "library":
            from .library import download
            return download(items_file=opt("--items-file"), reload=has("--reload"))
        if cmd == "sync":
            from .services import sync
            return sync()
        if cmd == "documents":
            from .documents import get_documents
            return get_documents()
        if cmd == "coding-setup":
            from .coding import setup_coding
            return setup_coding()
        if cmd == "code":
            from .coding import code
            return code(rest[0] if rest else None)
        if cmd == "sandbox-check":
            from .platform import current
            return current().sandbox_check(*(rest[:2]))
        if cmd == "schedule":
            from .platform import current
            p = current()
            what = rest[0] if rest else "status"
            if what == "on":
                ok = p.schedule_monthly()
                print("Monthly sync scheduled (1st of the month, 3:17 am)." if ok else "!! Couldn't schedule it.")
                return 0 if ok else 1
            if what == "off":
                p.unschedule_monthly()
                print("Monthly updates turned off.")
                return 0
            print("on" if p.monthly_scheduled() else "off")
            return 0
        if cmd == "models":
            from .model_plan import cli as models_cli
            return models_cli(rest)
        if cmd == "share":
            from .share import make_share
            return make_share(rest[0] if rest else None)
        if cmd == "open":
            from . import paths
            from .platform import current
            where = {"documents": paths.DOCS, "workspace": paths.WORKSPACE, "library": paths.LIB,
                     "software": paths.SOFTWARE, "logs": paths.LOGS}.get(rest[0] if rest else "")
            if not where:
                print("open documents|workspace|library|software|logs")
                return 2
            paths.ensure_dirs(where)
            current().open_path(where)
            return 0
        if cmd == "open-code":
            import os
            from . import paths
            from .platform import current
            target = rest[0] if rest else paths.WORKSPACE
            q = lambda x: "'" + x.replace("'", "'\\''") + "'"   # noqa: E731
            current().open_terminal([f"exec bash {q(os.path.join(paths.ROOT, 'code.sh'))} {q(target)}"], title="Coding agent")
            return 0
        if cmd in ("drives", "copy-to-drive", "erase-drive"):
            import json as _json
            from . import card
            from .platform import current
            if cmd == "drives":
                print(_json.dumps(current().external_volumes(), indent=1))
                return 0
            if cmd == "erase-drive":
                return card.erase_drive(opt("--disk"), yes=has("--yes"))
            data = tuple((opt("--data") or ",".join(card.DATA_CHOICES)).split(","))
            pos = [r for r in rest if not r.startswith("--") and r not in (opt("--data"), opt("--models"))]
            if not pos:
                print("copy-to-drive /path/to/drive  (see: drives)")
                return 2
            return card.copy_to_drive(pos[0], data, opt("--models") or "card")
        if cmd in ("make-card", "card-update", "import-from"):
            from . import card
            data = tuple((opt("--data") or ",".join(card.DATA_CHOICES)).split(","))
            models = opt("--models") or "card"
            if cmd == "make-card":
                return card.make_card(opt("--image"), opt("--disk"), data, models, yes=has("--yes"),
                                      models_from=opt("--models-from"),
                                      data_gb=float(opt("--data-gb")) if opt("--data-gb") else None)
            if cmd == "card-update":
                pos = [r for r in rest if not r.startswith("--") and r not in (opt("--data"), opt("--models"))]
                return card.card_update(pos[0] if pos else None, data, models)
            return card.import_from(rest[0]) if rest else (print("import-from PATH") or 2)
        if cmd == "terminal":
            from .terminal import open_offline_terminal
            return open_offline_terminal()
    except (ExternalError, components.ComponentError) as e:
        print(f"!! {e}")
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
