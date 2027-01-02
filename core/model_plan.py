"""Which AI models suit which computers: this one, another one, or a set of them (for a boot drive).

A computer is an id made of its kind and memory: "mac-32" (32 GB of shared memory), "nvidia-12"
(a 12 GB graphics card) or "cpu-16" (no NVIDIA card, 16 GB of RAM). The set to support is saved in
model-plan.json next to LocalLLM, so it travels with a drive. This computer's own choice is in
models.json (core/hardware.py)."""
import json
import os
import re

from . import hardware, ollama, paths
from .util import run, say

PLAN_FILE = os.path.join(paths.ROOT, "model-plan.json")
PRESETS = [
    ("nvidia-8", "NVIDIA 8 GB (e.g. RTX 4060)"), ("nvidia-12", "NVIDIA 12 GB (e.g. RTX 4070)"),
    ("nvidia-16", "NVIDIA 16 GB (e.g. RTX 4080)"), ("nvidia-24", "NVIDIA 24 GB (e.g. RTX 3090, 4090)"),
    ("nvidia-32", "NVIDIA 32 GB (e.g. RTX 5090)"),
    ("mac-16", "Mac, 16 GB"), ("mac-24", "Mac, 24 GB"), ("mac-32", "Mac, 32 GB"), ("mac-48", "Mac, 48 GB"),
    ("mac-64", "Mac, 64 GB"), ("mac-128", "Mac, 128 GB"),
    ("cpu-16", "No NVIDIA card, 16 GB RAM"), ("cpu-32", "No NVIDIA card, 32 GB RAM"),
]
KINDS = {"nvidia": "NVIDIA {} GB", "mac": "Mac, {} GB", "cpu": "No NVIDIA card, {} GB RAM"}
DEFAULT_DRIVE = ("nvidia-24", "nvidia-12")   # what a boot drive carries when nobody chose
ROLES = ("main", "coder")
MAX_OPTIONS = 5


class PlanError(ValueError):
    """Not a computer or model this can plan for."""


def computer(cid):
    """Hardware (as hardware.detect() returns it) for a computer id."""
    m = re.fullmatch(r"(nvidia|mac|cpu)-([1-9]\d{0,2})", cid) if isinstance(cid, str) else None
    if not m or not 4 <= int(m.group(2)) <= 512:
        raise PlanError("Use a computer like nvidia-12, mac-32 or cpu-16 (4 to 512 GB)")
    kind, gb = m.group(1), int(m.group(2))
    if kind == "mac":
        return {"gpu": "Apple Silicon (shared memory)", "gpu_gb": gb * 0.75, "ram_gb": gb}
    if kind == "nvidia":
        return {"gpu": f"NVIDIA {gb} GB", "gpu_gb": gb, "ram_gb": 32}
    return {"gpu": None, "gpu_gb": 0, "ram_gb": gb}


def label(cid):
    kind, gb = cid.split("-")
    return dict(PRESETS).get(cid) or KINDS[kind].format(gb)


def fits(tag, hw):
    """Rough: the model's file plus room for a long conversation must fit in the usable memory."""
    return hardware.APPROX_GB[tag] * 1.15 + 1 <= hardware.usable_gb(hw)


def default(hw, role):
    return hardware.TIERS[hardware._tier(hw)][2][role][0]


def options(hw, role):
    """Models to offer for a role: the recommended one first, then others that fit, largest first."""
    first = default(hw, role)
    rest = [t for t, (_, roles, _) in hardware.CATALOG.items() if role in roles and t != first and fits(t, hw)]
    rest.sort(key=lambda t: -hardware.APPROX_GB[t])
    return [{"name": t, "gb": hardware.APPROX_GB[t], "note": hardware.CATALOG[t][2], "recommended": t == first}
            for t in [first] + rest[:MAX_OPTIONS - 1]]


def describe(hw, roles=ROLES):
    return {"hw": hw, "usable_gb": round(hardware.usable_gb(hw), 1), "options": {r: options(hw, r) for r in roles}}


def check_pick(hw, pick, roles=ROLES):
    """Validates {role: tag} against what is offered for this hardware; fills in recommended ones."""
    if not isinstance(pick, dict) or pick.keys() - set(roles):
        raise PlanError("Choose a chat model and a coding model")
    out = {}
    for role in roles:
        tag = pick.get(role) or default(hw, role)
        if tag not in [o["name"] for o in options(hw, role)]:
            raise PlanError(f"{tag} isn't offered for that computer")
        out[role] = tag
    return out


def load():
    """{computer id: {"main": tag, "coder": tag}}; {} when nobody chose. Ignores entries it can't use."""
    try:
        with open(PLAN_FILE, encoding="utf-8") as f:
            data = json.load(f)["computers"]
        items = list(data.items())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    out = {}
    for cid, pick in items:
        try:
            out[cid] = check_pick(computer(cid), pick)
        except PlanError:
            continue
    return out


def save(computers):
    if not isinstance(computers, dict) or len(computers) > 40:
        raise PlanError("Choose which computers to support")
    clean = {cid: check_pick(computer(cid), pick) for cid, pick in computers.items()}
    tmp = PLAN_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"computers": clean}, f, indent=1)
        f.write("\n")
    os.replace(tmp, PLAN_FILE)
    return clean


def drive_models():
    """Every model a drive needs, without duplicates, for the computers it should support."""
    picks = load() or {cid: check_pick(computer(cid), {}) for cid in DEFAULT_DRIVE}
    names = [tag for pick in picks.values() for tag in pick.values()] + [tags[0] for tags in hardware.ALWAYS.values()]
    return list(dict.fromkeys(names))


def preferences(hw, role):
    """Tags to try on a computer that skipped setup, best first: what was chosen for a computer like
    it, its recommended models, anything else that fits, then the recommendations for smaller ones."""
    usable = hardware.usable_gb(hw)
    similar = [(hardware.usable_gb(computer(cid)), pick[role]) for cid, pick in load().items()]
    # Real cards report a little less than their nominal size (e.g. 11.99 GB).
    chosen = [tag for gb, tag in sorted(similar, reverse=True) if gb <= usable + 0.5]
    near = chosen[:1]
    tiers = [t[2][role] for t in hardware.TIERS[hardware._tier(hw):]]
    others = [o["name"] for o in options(hw, role)]
    return list(dict.fromkeys(near + tiers[0] + chosen + others + [t for tags in tiers[1:] for t in tags]))


def get(pick=None, this=True):
    """Downloads the models for the saved set of computers and, if this is set, for this one."""
    if ollama.external_model():
        say("!! Models are read-only with external Ollama.")
        return 1
    from . import services
    p = hardware.plan()
    roles = [r for r in ROLES if r in p["roles"]]
    wanted = [tag for c in load().values() for tag in c.values()]
    mine = {}
    if this:
        mine = check_pick(p["hw"], pick or {}, roles)
        mine.update({r: p["roles"][r][0] for r in hardware.ALWAYS if r in p["roles"]})
    if wanted:
        wanted += [tags[0] for tags in hardware.ALWAYS.values()]
    todo = list(dict.fromkeys(list(mine.values()) + wanted))
    if not services.ollama_up():
        if mine:
            hardware.save(mine, p, picked=True)
        say("Choice saved. Ollama isn't running yet: run setup (Setup tab, step 1), which downloads this computer's "
            "models, then download again here for the other computers.")
        return 0
    failed = []
    for i, tag in enumerate(todo, 1):
        say(f"--- {i} of {len(todo)}: {tag} (about {hardware.APPROX_GB.get(tag, 0):g} GB)")
        if run(["ollama", "pull", tag]) != 0:
            failed.append(tag)
    if mine and not set(mine.values()) & set(failed):
        hardware.save(mine, p, picked=True)
        say(f"  ✓ this computer now uses {', '.join(mine[r] for r in roles)}")
        if services.chat_up():
            say("--- Updating the chat to use them")
            services.start(open_browser=False)
    elif mine:
        say("!! Not every model for this computer downloaded, so it keeps the ones it had.")
    if failed:
        say(f"!! Couldn't download: {', '.join(failed)}. Check the internet connection and free space, then try again.")
    return 1 if failed else 0


def cli(args):
    """models [ID] | models support [ID...] | models get [--main TAG] [--coder TAG] [--drive-only]"""
    verb = args[0] if args else ""
    try:
        if verb == "support":
            save({cid: {} for cid in args[1:]})
            say("A drive will carry: " + ", ".join(drive_models()))
            return 0
        if verb == "get":
            pick, rest = {}, args[1:]
            for role in ROLES:
                if f"--{role}" in rest:
                    i = rest.index(f"--{role}")
                    if i + 1 >= len(rest):
                        raise PlanError(f"--{role} needs a model")
                    pick[role] = rest[i + 1]
            return get(pick, this="--drive-only" not in rest)
        hw = computer(verb) if verb else hardware.detect()
        say(f"{label(verb) if verb else 'This computer'}: {hw['gpu'] or 'no NVIDIA card'}, "
            f"{hardware.usable_gb(hw):.1f} GB usable for models")
        for role in ROLES:
            say(hardware.ROLE_LABELS[role])
            for o in options(hw, role):
                say(f"  {'*' if o['recommended'] else ' '} {o['name']:<22} {o['gb']:>5g} GB  {o['note']}")
        say("* recommended")
        return 0
    except PlanError as e:
        say(f"!! {e}")
        return 2
