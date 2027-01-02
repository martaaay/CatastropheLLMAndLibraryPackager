"""The LocalLLM card (micro SD / USB): a PC with an NVIDIA RTX card boots from it into the offline AI,
and any computer can read it as a regular disk to install from.

  make-card --image IMG [--disk ID] [--data ...] [--models ...]   write the image, add the data area, fill it
  card-update [PATH] [--data ...] [--models ...]                  refresh the data on an existing card
  import-from PATH                                                 install library/documents/software/models
                                                                   from a card (or any LocalLLM copy)

Card layout: partition 1 = boot (FAT), 2 = Linux system (ext4), 3 = "LOCALLLM" (exFAT, the rest):
  LOCALLLM/LocalLLM/   this folder: scripts + library + documents + software
  LOCALLLM/models/     Ollama models (same layout as ~/.ollama/models)
  LOCALLLM/README.txt  what this card is and how to use it"""
import gzip
import json
import os
import shutil
import sys
import time

from . import gpt, ollama, paths
from .platform import current
from .share import _skip as share_skip, private_component_state
from .util import human, say

DATA_CHOICES = ("library", "documents", "software", "models")
DRIVE_README = """This drive holds a copy of LocalLLM: an offline AI (chat + coding) with an offline library.

INSTALL ON A COMPUTER FROM IT (Mac or Ubuntu)
  1. Copy the LocalLLM folder from this drive to the computer (e.g. your home folder).
  2. In a terminal, in that folder:   bash install.sh --no-library      (needs internet for the apps)
  3. Then copy the library, documents, software and AI models from the drive instead of downloading them:
                                     bash core/run.sh import-from /path/to/this/drive

To make it bootable later (boots a PC with an NVIDIA card into the offline AI), use the control
panel: Setup > LocalLLM card > Write card. That erases the drive first.
"""

CARD_README = """This is a LocalLLM card: an offline AI (chat + coding) with an offline library.

BOOT A PC FROM IT (NVIDIA RTX graphics card recommended)
  1. Plug the card into the PC (a USB 3 card reader works best), turn the PC on and open its boot menu
     (usually F12, F11, F8 or Esc right after power-on). Pick the USB/card entry ("UEFI: ...").
     If it refuses: turn off "Secure Boot" in the PC's firmware settings, or use the Safe graphics entry.
  2. It signs in by itself (user "localllm", password "localllm") and opens the chat in Firefox.
     Everything runs on the PC; nothing is installed on its own drives.

INSTALL ON A COMPUTER FROM IT
  Mac or Linux: open a terminal and run   bash /path/to/LOCALLLM/LocalLLM/install.sh
  then, to copy the library etc. instead of downloading:
                                           bash /path/to/LOCALLLM/LocalLLM/core/run.sh import-from /path/to/LOCALLLM/LocalLLM
  (Easier: copy the LocalLLM folder to the computer first, run install.sh --no-library, then import-from.)

The models/ folder holds the AI models; LocalLLM/library the offline Wikipedia etc.
"""


# ------------------------------------------------------------------ copying
def _copy_tree(src, dst, skip=None, label=""):
    """Copies files that are missing or a different size (so re-running resumes). Ignores permissions
    (exFAT has none). Returns bytes copied."""
    total, copied, t0 = 0, 0, time.time()
    todo = []
    for d, dirs, files in os.walk(src):
        rel_d = os.path.relpath(d, src)
        dirs[:] = [x for x in dirs if not (skip and skip(os.path.normpath(os.path.join(rel_d, x))))]
        for f in files:
            rel = os.path.normpath(os.path.join(rel_d, f))
            if skip and skip(rel):
                continue
            s = os.path.join(d, f)
            if os.path.islink(s) or not os.path.isfile(s):
                continue
            t = os.path.join(dst, rel)
            size = os.path.getsize(s)
            if os.path.exists(t) and os.path.getsize(t) == size:
                continue
            todo.append((s, t, size))
            total += size
    if not todo:
        say(f"  ✓ {label or os.path.basename(src)}: already up to date")
        return 0
    say(f"  · {label or os.path.basename(src)}: {len(todo)} file(s), {human(total)}")
    last = 0
    for s, t, size in todo:
        os.makedirs(os.path.dirname(t), exist_ok=True)
        tmp = t + ".copying"
        with open(s, "rb") as fi, open(tmp, "wb") as fo:
            while True:
                chunk = fi.read(8 << 20)
                if not chunk:
                    break
                fo.write(chunk)
                copied += len(chunk)
                if time.time() - last > 5:
                    last = time.time()
                    rate = copied / max(1, time.time() - t0)
                    say(f"    {100 * copied / total:5.1f}%  {human(copied)} of {human(total)}  ({human(rate)}/s)")
        os.replace(tmp, t)
    say(f"  ✓ {label or os.path.basename(src)}: copied {human(copied)}")
    return copied


def ollama_models_dir():
    if paths.MODELS_DIR:
        return paths.MODELS_DIR
    if os.environ.get("OLLAMA_MODELS"):
        return os.environ["OLLAMA_MODELS"]
    for d in (os.path.join(paths.HOME, ".ollama", "models"), "/usr/share/ollama/.ollama/models"):
        if os.path.isdir(os.path.join(d, "manifests")):
            return d
    return os.path.join(paths.HOME, ".ollama", "models")


def list_models(models_dir):
    """{name:tag: [relative paths of manifest + blobs], ...} and sizes."""
    out = {}
    root = os.path.join(models_dir, "manifests")
    for d, _, files in os.walk(root):
        for f in files:
            mpath = os.path.join(d, f)
            rel = os.path.relpath(mpath, root).split(os.sep)   # registry/namespace/name/tag
            if len(rel) < 3:
                continue
            name = (rel[-2] if rel[-3] == "library" else "/".join(rel[1:-1])) + ":" + rel[-1]
            try:
                m = json.load(open(mpath))
            except Exception:
                continue
            files_ = [os.path.relpath(mpath, models_dir)]
            size = 0
            for layer in [m.get("config", {})] + m.get("layers", []):
                dg = layer.get("digest")
                if dg:
                    b = os.path.join("blobs", dg.replace(":", "-"))
                    files_.append(b)
                    size += layer.get("size", 0)
            out[name] = {"files": files_, "bytes": size}
    return out


def card_model_names():
    """Models for PCs with RTX cards: the 24 GB and 8-12 GB choices, plus autocomplete + embeddings."""
    from .hardware import ALWAYS, TIERS
    names = []
    for _, tier, roles in TIERS:
        if tier in ("24 GB", "8-12 GB"):
            names += [tags[0] for tags in roles.values()]
    return names + [tags[0] for tags in ALWAYS.values()]


def ensure_card_models():
    """Downloads (into this computer's Ollama) the card models that aren't here yet. Needs internet."""
    from .util import online, run
    if ollama.external_model():
        return False
    have = set(list_models(ollama_models_dir()))
    missing = [m for m in card_model_names() if m not in have and m + ":latest" not in have]
    if not missing:
        return True
    if not online():
        say(f"  ·  offline: can't download {', '.join(missing)} for the card; copying what's here")
        return False
    for m in missing:
        say(f"--- getting {m} for the card")
        run(["ollama", "pull", m])
    return True


def copy_models(src_dir, dst_dir, which="all"):
    models = list_models(src_dir)
    if which == "none" or not models:
        return 0
    if which == "card":
        want = set(card_model_names())
        names = [n for n in models if n in want or n.replace(":latest", "") in want]
    elif which == "chosen":
        from .hardware import chosen
        want = set(chosen().values())
        names = [n for n in models if n in want or n.split(":")[0] in want]
    elif which == "all":
        names = list(models)
    else:
        names = [n for n in models if n in which.split(",")]
    files = sorted({f for n in names for f in models[n]["files"]})
    say(f"  · models: {', '.join(names) or '(none)'}")
    wanted = set(files)
    return _copy_tree(src_dir, dst_dir, skip=lambda rel: os.path.isfile(os.path.join(src_dir, rel)) and rel not in wanted,
                      label="models")


def copy_localllm(dst_root, data, src_root=None):
    """Copies LocalLLM (code always; library/documents/software if chosen) into dst_root/LocalLLM."""
    src_root = src_root or paths.ROOT

    def skip(rel):
        parts = rel.split(os.sep)
        if private_component_state(parts[-1]) or parts[-1].endswith((".part", ".copying")):
            return True
        if parts[0] in ("library", "documents"):
            return parts[0] not in data
        if parts[0] == "software" and len(parts) > 1 and parts[1] not in ("bin", "manage.py", "offline-env.sh", "serve.sh"):
            return "software" not in data
        if parts[0] == "software" and parts[-1] == "manifest.json":
            return "software" not in data
        return share_skip(rel) and parts[0] not in ("library", "documents", "software")

    return _copy_tree(src_root, os.path.join(dst_root, "LocalLLM"), skip=skip, label="LocalLLM")


# ------------------------------------------------------------------ writing the card
def _confirm(disk, yes):
    say("")
    say(f"  Card:  {disk['name']}  ({human(disk['size'])})  {disk['dev']}")
    say("  EVERYTHING ON IT WILL BE ERASED.")
    if yes:
        return True
    try:
        ans = input('  Type ERASE to continue: ')
    except EOFError:
        return False
    return ans.strip() == "ERASE"


def _pick_disk(disks, want):
    if want:
        d = next((x for x in disks if want in (x["id"], x["dev"])), None)
        if not d:
            say(f"!! {want} isn't one of the removable disks:")
        return d
    if not disks:
        return None
    say("Removable disks:")
    for i, d in enumerate(disks, 1):
        say(f"  {i}. {d['name']}  {human(d['size'])}  ({d['dev']})")
    try:
        n = int(input("Which one is the card? Number: ").strip())
        return disks[n - 1]
    except (ValueError, IndexError, EOFError):
        return None


def write_image(image, raw_dev):
    """Streams the (gzip-compressed) image onto the device. Returns the image's size in bytes."""
    opener = gzip.open if image.endswith(".gz") else open
    written, t0, last = 0, time.time(), 0
    meta = image[:-len(".img.gz")] + ".json" if image.endswith(".img.gz") else None
    total = json.load(open(meta))["bytes"] if meta and os.path.exists(meta) else 0
    buf_size = 4 << 20
    with opener(image, "rb") as src, open(raw_dev, "r+b", buffering=0) as dst:
        while True:
            chunk = src.read(buf_size)
            if not chunk:
                break
            if len(chunk) % 512:
                chunk += b"\0" * (512 - len(chunk) % 512)
            dst.write(chunk)
            written += len(chunk)
            if time.time() - last > 5:
                last = time.time()
                pct = f"{100 * written / total:5.1f}%  " if total else ""
                say(f"    {pct}{human(written)} written ({human(written / max(1, time.time() - t0))}/s)")
        os.fsync(dst.fileno())
    return written


WORK_MIN = 20 * 2**30   # below this, no separate work area (projects stay on the system area)


def data_area_size(free, need, data_gb=None):
    """How much of the free space becomes the shared exFAT area; the rest is the Linux work area
    (projects, AI workspace, chats, caches when booted). Default: what's needed + 25% + 50 GB to grow."""
    want = int(data_gb * 2**30) if data_gb else int(need * 1.25) + 50 * 2**30
    if free - want < WORK_MIN:
        return free
    return max(want, 64 * 2**30)


def make_card(image=None, disk_id=None, data=DATA_CHOICES, models="card", yes=False, models_from=None, data_gb=None):
    plat = current()
    if not image or not os.path.exists(image):
        say("!! Give the system image: --image bootcard/out/LocalLLM-bootcard-....img.gz  (build it with bootcard/build-image.sh)")
        return 2
    if os.geteuid() != 0:
        if models == "card" and "models" in data:
            ensure_card_models()
        say("Writing a card needs administrator rights; asking for your password...")
        args = [sys.executable, paths.CLI, "make-card", "--image", os.path.abspath(image)] + \
               (["--data-gb", str(data_gb)] if data_gb else []) + [
                "--data", ",".join(data), "--models", models, "--models-from", ollama_models_dir(),
                "--state", paths.STATE] + (["--disk", disk_id] if disk_id else []) + (["--yes"] if yes else [])
        os.execvp("sudo", ["sudo", "-E"] + args)
    disks = plat.removable_disks()
    disk = _pick_disk(disks, disk_id)
    if not disk:
        say("!! No card picked. Plug it in (a USB card reader works best) and try again.")
        return 2
    if not _confirm(disk, yes):
        say("Cancelled; nothing was changed.")
        return 1
    say("1/4 Unmounting the card")
    plat.unmount_disk(disk)
    say(f"2/4 Writing the system image ({os.path.basename(image)})")
    write_image(image, disk["raw"])
    sectors = disk["size"] // 512
    free = gpt.free_after_last(disk["raw"], sectors) * 512
    data_bytes = data_area_size(free, space_needed(data, models, models_from), data_gb)
    work = free - data_bytes
    say(f"3/4 Adding the shared data area: exFAT, {human(data_bytes)}"
        + (f" (the other {human(work)} becomes the Linux work area for projects, made on first boot)" if work > 0 else ""))
    num, first, last = gpt.fill_rest(disk["raw"], sectors, size_sectors=data_bytes // 512 if work > 0 else None)
    plat.reread_partitions(disk)
    part = plat.partition_device(disk, num)
    if not plat.format_exfat(part, "LOCALLLM"):
        say("!! Couldn't format the data area")
        return 1
    mount = plat.mount_partition(part, "LOCALLLM")
    if not mount:
        say("!! Couldn't open the data area")
        return 1
    say(f"4/4 Copying onto the card ({mount})")
    rc = fill_card(mount, data, models, models_from, readme=CARD_README)
    plat.eject_disk(disk)
    say("Done. You can remove the card." if rc == 0 else "Finished with problems (see above).")
    return rc


def fill_card(mount, data=DATA_CHOICES, models="card", models_from=None, readme=None):
    total_need = 0
    card_lib = os.path.join(mount, "LocalLLM", "library")
    if "library" in data and os.path.isdir(paths.LIB):
        for f in os.listdir(paths.LIB):
            if f.endswith(".zim") and not os.path.exists(os.path.join(card_lib, f)):
                total_need += os.path.getsize(os.path.join(paths.LIB, f))
        here = set(os.listdir(paths.LIB))
        if os.path.isdir(card_lib):   # old versions that will be removed free their space
            total_need -= sum(os.path.getsize(os.path.join(card_lib, f)) for f in os.listdir(card_lib)
                              if f.endswith(".zim") and f not in here)
    free = shutil.disk_usage(mount).free
    if total_need > free:
        say(f"!! The new library files need {human(total_need)} but the card has {human(free)} free. "
            "Choose fewer collections (control panel > Library) or a bigger card.")
        return 1
    if "library" in data:   # drop collections this computer no longer has, first, to make room (e.g. last month's Wikipedia)
        card_lib = os.path.join(mount, "LocalLLM", "library")
        here = set(os.listdir(paths.LIB)) if os.path.isdir(paths.LIB) else set()
        for f in os.listdir(card_lib) if os.path.isdir(card_lib) else []:
            if f.endswith(".zim") and f not in here:
                os.remove(os.path.join(card_lib, f))
                say(f"  · removed old {f} from the card")
    copy_localllm(mount, data)
    if "models" in data and models != "none":
        copy_models(models_from or ollama_models_dir(), os.path.join(mount, "models"), models)
    rm = os.path.join(mount, "README.txt")
    if readme or not os.path.exists(rm):   # keep the boot card's README on a boot card
        with open(rm, "w") as f:
            f.write(readme or DRIVE_README)
    say(f"  ✓ done; {human(shutil.disk_usage(mount).free)} free on the drive")
    return 0


def card_update(path=None, data=DATA_CHOICES, models="card"):
    mount = path or current().find_volume("LOCALLLM")
    if not mount or not os.path.isdir(mount):
        say("!! Can't find the card's LOCALLLM data area. Plug the card in, or give its path.")
        return 2
    if os.path.basename(mount.rstrip("/")) == "LocalLLM":
        mount = os.path.dirname(mount.rstrip("/"))
    say(f"Updating the card at {mount}")
    if models == "card" and "models" in data:
        ensure_card_models()
    return fill_card(mount, data, models)


def import_from(src):
    """Installs library/documents/software/models from a card or another LocalLLM copy."""
    src = os.path.abspath(src)
    root = src if os.path.exists(os.path.join(src, "localllm.py")) else os.path.join(src, "LocalLLM")
    if not os.path.exists(os.path.join(root, "localllm.py")):
        say(f"!! {src} doesn't look like a LocalLLM card or folder")
        return 2
    if os.path.realpath(root) == paths.ROOT:
        say("!! That's this LocalLLM folder itself")
        return 2
    say(f"Importing from {root}")
    for sub in ("library", "documents"):
        if os.path.isdir(os.path.join(root, sub)):
            _copy_tree(os.path.join(root, sub), os.path.join(paths.ROOT, sub), label=sub,
                       skip=lambda rel: rel.endswith((".part", ".copying")))
    sw = os.path.join(root, "software")
    if os.path.isdir(sw):
        _copy_tree(sw, paths.SOFTWARE, label="software",
                   skip=lambda rel: rel in ("manage.py", "offline-env.sh", "serve.sh") or rel.startswith("bin" + os.sep))
    models_src = os.path.join(os.path.dirname(root), "models")
    if not ollama.external_model() and os.path.isdir(os.path.join(models_src, "manifests")):
        dst = ollama_models_dir()
        probe = dst
        while not os.path.exists(probe):
            probe = os.path.dirname(probe)
        if os.access(probe, os.W_OK):
            copy_models(models_src, dst, "all")
        else:
            say(f"  ·  models: run as administrator to copy into {dst}:  sudo bash core/run.sh import-from {src}")
    say("Done. Restart the chat (bash start.sh) to load the new library and documents.")
    return 0


# ------------------------------------------------------------------ copy onto any drive (no boot image)
GOOD_FS = ("exfat", "apfs", "hfs", "ext4", "ntfs", "btrfs", "xfs")


def drive_check(vol):
    """Problems (blocking) and notes for copying onto this volume."""
    fs = (vol.get("fs") or "").lower()
    problems, notes = [], []
    if fs in ("msdos", "vfat", "fat32", "fat", "fat16"):
        problems.append("FAT32 can't hold files over 4 GB (Wikipedia is ~110 GB). Erase it as exFAT first.")
    elif fs in ("apfs", "hfs"):
        notes.append("Mac format: Windows and Linux PCs can't read it. Erase as exFAT to use it everywhere.")
    elif fs == "ntfs":
        notes.append("NTFS: Macs can read but not write it, so updating it from the Mac won't work.")
    return problems, notes


def space_needed(data=DATA_CHOICES, models="card", models_from=None):
    need = 0
    if "library" in data and os.path.isdir(paths.LIB):
        need += sum(os.path.getsize(os.path.join(paths.LIB, f)) for f in os.listdir(paths.LIB) if f.endswith(".zim"))
    for sub, key in ((paths.DOCS, "documents"), (paths.SOFTWARE, "software")):
        if key in data and os.path.isdir(sub):
            need += sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(sub) for f in fs)
    if "models" in data and models != "none":
        ms = list_models(models_from or ollama_models_dir())
        want = set(card_model_names()) if models == "card" else None
        need += sum(v["bytes"] for k, v in ms.items() if want is None or k in want or k.replace(":latest", "") in want)
    return need


def copy_to_drive(mount, data=DATA_CHOICES, models="card"):
    """Copies LocalLLM + library + documents + software + models onto a mounted drive (nothing erased)."""
    vols = {v["mount"]: v for v in current().external_volumes()}
    vol = vols.get(mount) or vols.get(os.path.realpath(mount))
    if not vol:
        say(f"!! {mount} isn't a connected external drive")
        return 2
    problems, notes = drive_check(vol)
    for p in problems:
        say(f"!! {p}")
    if problems:
        return 2
    for n in notes:
        say(f"  ·  {n}")
    if models == "card" and "models" in data:
        ensure_card_models()
    say(f"Copying onto {vol['label'] or vol['mount']} ({human(shutil.disk_usage(mount).free)} free)")
    return fill_card(mount, data, models)


def erase_drive(disk_id=None, label="LOCALLLM", yes=False):
    """Erases a whole external drive as exFAT (readable by Mac, Windows and Linux)."""
    plat = current()
    disk = _pick_disk(plat.removable_disks(), disk_id)
    if not disk:
        say("!! No drive picked.")
        return 2
    if not _confirm(disk, yes):
        say("Cancelled; nothing was changed.")
        return 1
    mount = plat.erase_exfat(disk, label)
    if not mount:
        say("!! Erasing failed (see above)")
        return 1
    say(f"✓ Erased as exFAT and opened at {mount}. Now copy onto it from the control panel (Setup > Copy to a drive).")
    return 0

