"""Picks AI models that fit this computer's graphics memory.

Macs share memory between CPU and GPU, so about 3/4 of RAM counts. On a PC the NVIDIA card's own
memory (VRAM) decides what runs fast; system RAM lets a bigger model spill over, slower.
The choice is saved in models.json (written by setup) so everything else uses the same models."""
import json
import os
import re
import sys

from . import ollama, paths
from .cli import component_choices
from .util import capture, which

MODELS_FILE = os.path.join(paths.STATE, "models.json")   # per computer (a boot card moves between PCs)

# (minimum GB of usable GPU memory, tier name, {role: [preferred tag, fallbacks...]})
TIERS = [
    (44, "large", {"main": ["qwen4:35b-a3b", "qwen3.6:35b", "qwen3:30b"], "coder": ["qwen3-coder:30b"]}),
    (20, "24 GB", {"main": ["qwen3:30b"], "coder": ["qwen3-coder:30b"]}),
    (14, "16 GB", {"main": ["qwen3:14b"], "coder": ["qwen2.5-coder:14b"]}),
    (7, "8-12 GB", {"main": ["qwen3:8b"], "coder": ["qwen2.5-coder:7b"]}),
    (0, "small", {"main": ["qwen3:4b"], "coder": ["qwen2.5-coder:3b"]}),
]
ALWAYS = {"autocomplete": ["qwen2.5-coder:1.5b"], "embed": ["nomic-embed-text"]}
ROLE_LABELS = {"main": "Main chat model (Offline Assistant)", "coder": "Coding agent",
               "autocomplete": "Editor autocomplete", "embed": "Document search (embeddings)"}
# Models offered in the picker: tag -> (download GB, roles, note). Sizes from ollama.com, January 2027;
# where a tag's size differs per platform, the larger one. Chat models must support tool calling
# (the Offline Assistant searches the library with it).
CATALOG = {
    "qwen3.5:122b": (81, ("main",), "Largest; also reads images"),
    "gpt-oss:120b": (65, ("main", "coder"), "OpenAI's open model; fast for its size"),
    "qwen3-coder-next": (52, ("coder",), "Largest coding model offered"),
    "qwen4:35b-a3b": (37, ("main",), "Newest Qwen; also reads images"),
    "qwen3.5:35b": (22, ("main",), "Fast for its size; also reads images"),
    "gemma4:31b": (20, ("main",), "Google's open model; also reads images"),
    "qwen3.8:27b": (19, ("main",), "Newer than Qwen 3; also reads images; slower"),
    "gemma4:26b": (19, ("main",), "Google's open model; fast for its size; also reads images"),
    "qwen3:30b": (19, ("main",), "Fast for its size"),
    "qwen3-coder:30b": (19, ("coder",), "Fast for its size"),
    "devstral-small-2:24b": (15, ("coder",), "Mistral's coding-agent model; slower"),
    "gpt-oss:20b": (14, ("main", "coder"), "OpenAI's open model; fast for its size"),
    "qwen3:14b": (9.3, ("main",), ""),
    "qwen2.5-coder:14b": (9, ("coder",), ""),
    "gemma4:12b": (8, ("main",), "Google's open model; also reads images"),
    "qwen3.5:9b": (7.6, ("main",), "Newer than Qwen 3; also reads images"),
    "qwen3:8b": (5.2, ("main",), ""),
    "qwen2.5-coder:7b": (4.7, ("coder",), ""),
    "qwen3.5:4b": (4, ("main",), "Newer than Qwen 3; also reads images"),
    "qwen3.5:2b": (3.1, ("main",), "Smallest chat model offered"),
    "qwen3:4b": (2.6, ("main",), ""),
    "qwen2.5-coder:3b": (1.9, ("coder",), ""),
}
APPROX_GB = {**{tag: gb for tag, (gb, _, _) in CATALOG.items()},
             "qwen3.6:35b": 36, "qwen2.5-coder:1.5b": 1, "nomic-embed-text": 0.3}


def detect():
    """{'gpu': name, 'gpu_gb': usable GPU memory, 'ram_gb': system RAM}"""
    ram = 0
    if sys.platform == "darwin":
        rc, out = capture(["sysctl", "-n", "hw.memsize"])
        ram = int(out.strip()) / 2 ** 30 if rc == 0 and out.strip().isdigit() else 0
        return {"gpu": "Apple Silicon (shared memory)", "gpu_gb": round(ram * 0.75, 1), "ram_gb": round(ram, 1)}
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal:"):
                ram = int(line.split()[1]) / 2 ** 20
    except OSError:
        pass
    if which("nvidia-smi"):
        rc, out = capture(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
        cards = []
        for line in out.splitlines() if rc == 0 else []:
            m = re.match(r"(.+),\s*(\d+)", line.strip())
            if m:
                cards.append((m.group(1).strip(), int(m.group(2)) / 1024))
        if cards:
            best = max(cards, key=lambda c: c[1])
            return {"gpu": best[0], "gpu_gb": round(best[1], 1), "ram_gb": round(ram, 1)}
    return {"gpu": None, "gpu_gb": 0, "ram_gb": round(ram, 1)}


def _active_roles(models):
    if component_choices()["coding"]:
        return models
    return {role: tag for role, tag in models.items() if role in ("main", "embed")}


def usable_gb(hw):
    """Memory a model can use. No GPU: CPU only, keep it small and quick."""
    return hw["gpu_gb"] if hw["gpu"] else min(7.9, hw["ram_gb"] / 4)


def _tier(hw):
    return next(i for i, t in enumerate(TIERS) if usable_gb(hw) >= t[0])


def plan(hw=None):
    """{'tier', 'hw', 'roles': {role: [tags...]}} for this computer (or the given hardware)."""
    hw = hw or detect()
    _, name, roles = TIERS[_tier(hw)]
    return {"tier": name, "hw": hw, "roles": _active_roles(dict(roles, **ALWAYS))}


def _saved_models():
    try:
        with open(MODELS_FILE) as f:
            saved = json.load(f)["models"]
            if isinstance(saved, dict) and all(isinstance(t, str) for t in saved.values()):
                return saved
    except (OSError, ValueError, KeyError, TypeError):
        return None


def chosen():
    """The models setup installed ({role: tag}), or the plan's first choices."""
    saved = _saved_models()
    if saved is not None:
        return _active_roles(saved)
    return {r: tags[0] for r, tags in plan()["roles"].items()}


def coding_only_tags():
    """Exclude known coding downloads from refresh, never a shared chat or embedding tag."""
    if component_choices()["coding"]:
        return set()
    coding, chat = set(), set()
    for _, _, roles in TIERS:
        coding.update(roles["coder"])
        chat.update(roles["main"])
    coding.update(ALWAYS["autocomplete"])
    chat.update(ALWAYS["embed"])
    try:
        with open(paths.OPENCODE_CONFIG) as f:
            prefs = json.load(f)
    except (OSError, ValueError):
        prefs = {}
    if isinstance(prefs, dict):
        for key in ("model", "small_model"):
            model = prefs.get(key)
            if isinstance(model, str) and model.startswith("ollama/"):
                coding.add(model.removeprefix("ollama/"))
    for role, tag in (_saved_models() or {}).items():
        (coding if role in ("coder", "autocomplete") else chat).add(tag)
    return {ollama.canonical(t) for t in coding} - {ollama.canonical(t) for t in chat}


def _record():
    try:
        with open(MODELS_FILE) as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _hw_key(hw):
    return f"{hw.get('gpu') or 'cpu'}|{round(hw.get('gpu_gb') or hw.get('ram_gb') or 0)}"


def picked_models(hw):
    """The models someone picked for this hardware ({role: tag}), or {}."""
    entry = (_record().get("by_hardware") or {}).get(_hw_key(hw)) or {}
    return _active_roles(entry["models"]) if entry.get("picked") else {}


def save(models, p, picked=False):
    """Saves this computer's models. picked: a person chose them, so setup keeps them."""
    enabled = component_choices()["coding"]
    if not enabled:
        # Keep inactive role assignments for refresh filtering and later re-enablement.
        inactive = {r: t for r, t in (_saved_models() or {}).items() if r in ("coder", "autocomplete")}
        models = inactive | _active_roles(models)
    record = {"tier": p["tier"], "hardware": p["hw"], "models": models, "picked": picked}
    by_hardware = dict(_record().get("by_hardware") or {}, **{_hw_key(p["hw"]): {"models": models, "picked": picked}})
    with open(MODELS_FILE, "w") as f:
        json.dump(dict(record, by_hardware=by_hardware), f, indent=1)
    if enabled:
        apply_opencode(models.get("coder"))


def apply_opencode(coder):
    """Points the coding agent at the chosen coder model (opencode.json)."""
    if not coder:
        return
    try:
        with open(paths.OPENCODE_CONFIG) as f:
            cfg = json.load(f)
    except Exception:
        return
    want = f"ollama/{coder}"
    models = cfg.setdefault("provider", {}).setdefault("ollama", {}).setdefault("models", {})
    if cfg.get("model") == want and cfg.get("small_model") == want and coder in models:
        return
    cfg["model"] = cfg["small_model"] = want
    models.setdefault(coder, {"name": f"{coder} (local)", "tools": True, "limit": {"context": 65536, "output": 8192}})
    with open(paths.OPENCODE_CONFIG, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")


def recommended():
    """For the control panel's Models tab."""
    main = ollama.external_model()
    c = {"main": main, "embed": "nomic-embed-text"} if main else chosen()
    return [{"name": c[r], "role": ROLE_LABELS[r], "gb": APPROX_GB.get(c[r], 0)} for r in ROLE_LABELS if r in c]


def coder_model():
    try:
        return json.load(open(paths.OPENCODE_CONFIG))["model"]
    except Exception:
        return "ollama/" + chosen().get("coder", "qwen3-coder:30b")


def auto_choose():
    """For a computer that skipped setup (the boot card moving between PCs): picks, for each role, the
    best installed model that fits this computer and saves it (models.json + opencode.json).
    Does nothing if models.json was made on this hardware and its models are still installed."""
    from .util import http_ok
    import urllib.request
    if not http_ok("http://127.0.0.1:11434/api/version"):
        return None
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=5) as r:
            installed = {m["name"] for m in json.load(r).get("models", [])}
    except Exception:
        return None
    norm = lambda t: t if ":" in t else t + ":latest"   # noqa: E731
    have = lambda t: norm(t) in installed or t in installed   # noqa: E731
    cur = _active_roles(_saved_models() or {})
    p = plan()
    before = _record().get("hardware")
    moved = isinstance(before, dict) and _hw_key(before) != _hw_key(p["hw"])
    if cur and all(have(t) for t in cur.values()) and not moved:
        return cur
    from . import model_plan
    earlier = (_record().get("by_hardware") or {}).get(_hw_key(p["hw"])) or {}
    remembered = _active_roles(earlier.get("models") or {})
    if moved and remembered and all(have(t) for t in remembered.values()):   # been on this PC before
        save(remembered, p, picked=bool(earlier.get("picked")))
        return remembered
    got = {}
    for role in ("main", "coder"):
        if role not in p["roles"]:
            continue
        t = next((t for t in model_plan.preferences(p["hw"], role) if have(t)), None)
        if t:
            got[role] = t
    if cur.get("main") and "main" not in got:   # nothing installed fits better: keep what works
        return cur
    for role, tags in ALWAYS.items():
        if role not in p["roles"]:
            continue
        t = next((t for t in tags if have(t)), None)
        if t:
            got[role] = t
    if got:
        save(got, p)
    return got

