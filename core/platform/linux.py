"""Linux (Ubuntu 24.04+; other Debian-based distributions mostly work): apt, the official Ollama
installer (systemd service), systemd user timers, xdg/zenity/notify-send, an AppIndicator tray icon,
and the bubblewrap sandbox (linux_sandbox.py)."""
import json
import os
import platform as _pf
import re
import secrets
import shutil
import socket
import subprocess
import tempfile

from .. import components, ollama, paths
from ..util import capture, fetch_text, run, say, spawn, which
from . import linux_sandbox
from .base import Platform

APT_PACKAGES = ["curl", "git", "zstd", "exfatprogs", "libfuse2t64", "pciutils"]
DESKTOP_PACKAGES = ["zenity", "libnotify-bin", "python3-gi", "gir1.2-ayatanaappindicator3-0.1"]
OLLAMA_DROPIN = "/etc/systemd/system/ollama.service.d/localllm.conf"
USER_UNITS = os.path.join(paths.HOME, ".config", "systemd", "user")
TIMER = os.path.join(USER_UNITS, "localllm-sync.timer")
SERVICE = os.path.join(USER_UNITS, "localllm-sync.service")
AUTOSTART = os.path.join(paths.HOME, ".config", "autostart", "localllm-tray.desktop")
APPS = os.path.join(paths.HOME, ".local", "share", "applications")
CRON_TAG = "# localllm-monthly-sync"


def _registration_would_lose_state():
    external = ollama.external_model()
    return paths.STATE != paths.ROOT and (
        bool(external) or os.path.lexists(os.path.join(paths.STATE, "components.json"))
    )


def _sudo(cmd, interactive=True):
    """Runs a command as root. Interactive (asks for the password) only when someone is at a terminal."""
    if os.geteuid() == 0:
        return subprocess.call(cmd)
    if interactive and os.isatty(0):
        return subprocess.call(["sudo"] + cmd)
    return subprocess.call(["sudo", "-n"] + cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _arch():
    m = _pf.machine().lower()
    return {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(m, m)


class Linux(Platform):
    name = "linux"
    label = "Linux"
    sandbox_name = "bubblewrap"
    terminal_profile_name = "sandbox.args"

    # ------------------------------------------------------------------ installing
    def install_prerequisites(self):
        external = ollama.external_model()
        choices = components.load()
        sandbox = choices["coding"] or choices["terminal"]
        packages = APT_PACKAGES.copy()
        if sandbox:
            packages.append("bubblewrap")
        if choices["desktop"]:
            packages.extend(DESKTOP_PACKAGES)
        missing = [p for p in packages if capture(["dpkg", "-s", p])[0] != 0]
        missing = [p for p in missing if capture(["apt-cache", "show", p])[0] == 0]   # names differ between releases
        if missing and which("apt-get"):
            say(f"Installing system packages: {' '.join(missing)} (asks for your password)")
            if _sudo(["apt-get", "update", "-q"]) != 0 or _sudo(["apt-get", "install", "-y", "-q", *missing]) != 0:
                say("!! Couldn't install system packages. Run install.sh from a terminal so it can ask for your password.")
        if not external and not which("ollama"):
            say("Installing Ollama (official installer; asks for your password)...")
            if not os.isatty(0):
                say("!! Ollama's installer needs a terminal for the password. Run: bash install.sh")
            else:
                subprocess.call(["/bin/sh", "-c", "curl -fsSL https://ollama.com/install.sh | sh"])
        if sandbox:
            self._ensure_bwrap()
        if not which("uv"):
            run(["/bin/sh", "-c", "curl -LsSf https://astral.sh/uv/install.sh | sh"])
        if not self.kiwix_serve():
            self._kiwix_from_kiwix_org() or (which("apt-get") and _sudo(["apt-get", "install", "-y", "-q", "kiwix-tools"]))
        if not external:
            self._gpu_advice()
        return (bool(external) or bool(which("ollama"))) and bool(which("uv"))

    def _ensure_bwrap(self):
        """Ubuntu 24.04+ blocks unprivileged user namespaces unless an AppArmor profile allows the
        program. bubblewrap needs them for the AI sandbox, so allow it (only bwrap) if it's blocked."""
        b = linux_sandbox.bwrap()
        if not b:
            return False
        test = [b, "--unshare-all", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "/bin/true"]
        if capture(test)[0] == 0:
            return True
        if not os.path.isdir("/etc/apparmor.d"):
            say("!! bubblewrap can't create sandboxes on this system; the AI terminal and coding agent stay disabled.")
            return False
        say("Allowing bubblewrap to create sandboxes (Ubuntu's AppArmor setting; asks for your password)...")
        profile = ("abi <abi/4.0>,\ninclude <tunables/global>\n\n"
                   "# LocalLLM: let bubblewrap create user namespaces for the AI sandbox\n"
                   f"profile localllm-bwrap {b} flags=(unconfined) {{\n  userns,\n}}\n")
        tmp = tempfile.NamedTemporaryFile("w", delete=False)
        tmp.write(profile)
        tmp.close()
        os.chmod(tmp.name, 0o644)
        _sudo(["cp", tmp.name, "/etc/apparmor.d/localllm-bwrap"])
        _sudo(["apparmor_parser", "-r", "/etc/apparmor.d/localllm-bwrap"])
        os.remove(tmp.name)
        ok = capture(test)[0] == 0
        say("  ✓ bubblewrap can create sandboxes" if ok else
            "!! bubblewrap still can't create sandboxes; the AI terminal and coding agent stay disabled (see logs)")
        return ok

    def _kiwix_from_kiwix_org(self):
        rel = "https://download.kiwix.org/release/kiwix-tools"
        listing = fetch_text(rel + "/") or ""
        arch = _arch()
        names = sorted(set(re.findall(rf"kiwix-tools_linux-{arch}-[0-9][0-9.\-]*\.tar\.gz", listing)),
                       key=lambda n: [int(x) for x in re.findall(r"\d+", n.split(arch + "-", 1)[1])])
        if not names:
            say("!! Couldn't find kiwix-serve for this computer on kiwix.org; trying Ubuntu's package")
            return False
        t = names[-1]
        tmp = tempfile.mkdtemp()
        if run(["curl", "-fL", "-o", os.path.join(tmp, t), f"{rel}/{t}"]) != 0:
            return False
        run(["tar", "-xzf", os.path.join(tmp, t), "-C", tmp], quiet=True)
        paths.ensure_dirs(paths.BIN)
        for d, _, files in os.walk(tmp):
            for f in files:
                if f.startswith("kiwix-") and not f.endswith(".tar.gz"):
                    shutil.copy2(os.path.join(d, f), os.path.join(paths.BIN, f))
                    os.chmod(os.path.join(paths.BIN, f), 0o755)
        say(f"kiwix-serve installed in {paths.BIN}")
        return bool(self.kiwix_serve())

    def _gpu_advice(self):
        rc, out = capture(["lspci"])
        if rc == 0 and "NVIDIA" in out and not which("nvidia-smi"):
            say("!! This computer has an NVIDIA graphics card but no NVIDIA driver. For fast AI, run:")
            say("     sudo ubuntu-drivers install   then restart the computer")

    def install_opencode(self):
        if which("opencode"):
            return True
        run(["/bin/bash", "-c", "curl -fsSL https://opencode.ai/install | bash"])
        return bool(which("opencode"))

    def build_tray_app(self):
        """Tray icon + app-menu entries (needs python3-gi and the AppIndicator library from apt)."""
        if not components.load()["desktop"]:
            return True
        if _registration_would_lose_state():
            say("Skipping desktop launchers: they cannot inherit LOCALLLM_STATE. Run panel.sh from this shell.")
            return True
        icon = os.path.join(paths.ROOT, "menubar", "icon.svg")
        tray = os.path.join(paths.ROOT, "menubar", "linux_tray.py")
        os.makedirs(APPS, exist_ok=True)
        os.makedirs(os.path.dirname(AUTOSTART), exist_ok=True)
        q = lambda p: '"' + p.replace('"', '\\"') + '"'   # noqa: E731
        entries = {
            os.path.join(APPS, "localllm-tray.desktop"): ("Offline LLM + Data", f"/usr/bin/python3 {q(tray)}"),
            os.path.join(APPS, "localllm-panel.desktop"): ("LocalLLM Control Panel", f"/bin/bash {q(os.path.join(paths.ROOT, 'panel.sh'))}"),
            os.path.join(APPS, "localllm-offline-terminal.desktop"): (
                "Terminal for Offline Installs", f"/bin/bash {q(os.path.join(paths.ROOT, 'core', 'run.sh'))} terminal"),
        }
        for f, (name, cmd) in entries.items():
            with open(f, "w") as fh:
                fh.write(f"[Desktop Entry]\nType=Application\nName={name}\nExec={cmd}\nIcon={icon}\n"
                         "Terminal=false\nCategories=Utility;\n")
        ok = capture(["/usr/bin/python3", "-c",
                      "import gi; gi.require_version('AyatanaAppIndicator3','0.1'); from gi.repository import AyatanaAppIndicator3"])[0] == 0
        if not ok:
            say("!! Tray icon needs: sudo apt install python3-gi gir1.2-ayatanaappindicator3-0.1 (app-menu entries were added)")
            return False
        shutil.copy(os.path.join(APPS, "localllm-tray.desktop"), AUTOSTART)
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            if not self.any_matching("menubar/linux_tray.py"):
                spawn(["/usr/bin/python3", tray], "tray.log")
        say("Tray icon installed (starts at login; Ubuntu shows it at the top right).")
        return True

    # ------------------------------------------------------------------ Ollama (systemd service from the official installer)
    def _has_service(self):
        return capture(["systemctl", "cat", "ollama"])[0] == 0

    def configure_ollama(self, settings):
        if ollama.external_model():
            return
        if self._has_service():
            body = "[Service]\n" + "".join(f'Environment="{k}={v}"\n' for k, v in settings.items())
            try:
                cur = open(OLLAMA_DROPIN).read()
            except OSError:
                cur = ""
            if cur != body:
                tmp = tempfile.NamedTemporaryFile("w", delete=False)
                tmp.write(body)
                tmp.close()
                os.chmod(tmp.name, 0o644)
                if _sudo(["mkdir", "-p", os.path.dirname(OLLAMA_DROPIN)]) == 0 and \
                        _sudo(["cp", tmp.name, OLLAMA_DROPIN]) == 0:
                    _sudo(["systemctl", "daemon-reload"])
                os.remove(tmp.name)
        with open(os.path.join(paths.LOGS, "ollama.env"), "w") as f:   # for a user-run `ollama serve`
            f.write("".join(f"{k}={v}\n" for k, v in settings.items()))

    def start_ollama(self):
        if ollama.external_model():
            return
        from ..util import http_ok
        if http_ok("http://127.0.0.1:11434/api/version"):
            return
        if self._has_service() and _sudo(["systemctl", "start", "ollama"], interactive=False) == 0:
            return
        if which("ollama"):   # no service (or no permission): run it as this user
            env = {}
            try:
                for line in open(os.path.join(paths.LOGS, "ollama.env")):
                    k, _, v = line.strip().partition("=")
                    if k:
                        env[k] = v
            except FileNotFoundError:
                pass
            spawn(["ollama", "serve"], "ollama.log", extra_env=env)

    def restart_ollama(self):
        if ollama.external_model():
            return
        if self._has_service():
            _sudo(["systemctl", "restart", "ollama"])
        else:
            self.kill_matching("ollama serve")
            self.start_ollama()

    # ------------------------------------------------------------------ desktop
    def open_url(self, url):
        if which("xdg-open"):
            subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            super().open_url(url)

    def open_path(self, path):
        self.open_url(path)

    def notify(self, title, text):
        if which("notify-send"):
            capture(["notify-send", "-a", "LocalLLM", title, text])

    def choose_folder(self, prompt):
        if which("zenity"):
            rc, out = capture(["zenity", "--file-selection", "--directory", f"--title={prompt}"], timeout=600)
        elif which("kdialog"):
            rc, out = capture(["kdialog", "--getexistingdirectory", paths.HOME, "--title", prompt], timeout=600)
        else:
            say("!! No folder picker (install zenity): sudo apt install zenity")
            return None
        return out.strip().splitlines()[-1].rstrip("/") if rc == 0 and out.strip() else None

    def open_terminal(self, lines, title="LocalLLM"):
        paths.ensure_dirs()
        script = os.path.join(paths.LOGS, f".term-{secrets.token_hex(3)}.sh")
        with open(script, "w") as f:
            f.write("#!/bin/bash\nrm -f \"$0\"\n" + "\n".join(lines) + "\n")
        os.chmod(script, 0o700)
        for term in (["gnome-terminal", f"--title={title}", "--", "bash", script],
                     ["x-terminal-emulator", "-e", "bash", script],
                     ["konsole", "-e", "bash", script],
                     ["xfce4-terminal", "-x", "bash", script],
                     ["kitty", "bash", script],
                     ["xterm", "-T", title, "-e", "bash", script]):
            if which(term[0]):
                subprocess.Popen(term, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return
        say(f"!! No terminal app found. Run this yourself: bash {script}")

    def keep_awake(self, pid):
        if which("systemd-inhibit"):
            subprocess.Popen(["systemd-inhibit", "--what=sleep:idle", "--who=LocalLLM",
                              "--why=Downloading the offline library", "--mode=block",
                              "/bin/sh", "-c", f"while kill -0 {int(pid)} 2>/dev/null; do sleep 30; done"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def local_hostname(self):
        return socket.gethostname().split(".")[0] + ".local"

    def top_level_folders(self):
        return super().top_level_folders() + ["Public", "Templates", "snap"]

    def protected_folders(self):
        H = paths.HOME
        return super().protected_folders() + [os.path.join(H, d) for d in
                                              (".gnupg", ".config", ".mozilla", ".local/share/keyrings", ".pki")]

    # ------------------------------------------------------------------ monthly schedule (systemd user timer)
    def schedule_monthly(self):
        if _registration_would_lose_state():
            raise ollama.ExternalError("Monthly sync cannot inherit LOCALLLM_STATE; run sync.sh manually.")
        os.makedirs(USER_UNITS, exist_ok=True)
        with open(SERVICE, "w") as f:
            f.write(f"[Unit]\nDescription=LocalLLM monthly library + model update\n\n[Service]\nType=oneshot\n"
                    f"ExecStart=/bin/bash \"{os.path.join(paths.ROOT, 'sync.sh')}\"\n")
        with open(TIMER, "w") as f:
            f.write("[Unit]\nDescription=LocalLLM monthly update\n\n[Timer]\nOnCalendar=*-*-01 03:17:00\n"
                    "Persistent=true\n\n[Install]\nWantedBy=timers.target\n")
        capture(["systemctl", "--user", "daemon-reload"])
        if capture(["systemctl", "--user", "enable", "--now", "localllm-sync.timer"])[0] == 0:
            return True
        for f in (TIMER, SERVICE):   # no systemd user session: fall back to cron
            os.remove(f)
        if not which("crontab"):
            return False
        cur = capture(["crontab", "-l"])[1] if capture(["crontab", "-l"])[0] == 0 else ""
        lines = [l for l in cur.splitlines() if CRON_TAG not in l]
        lines.append(f'17 3 1 * * /bin/bash "{os.path.join(paths.ROOT, "sync.sh")}" {CRON_TAG}')
        p = subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True, capture_output=True)
        return p.returncode == 0

    def unschedule_monthly(self):
        capture(["systemctl", "--user", "disable", "--now", "localllm-sync.timer"])
        for f in (TIMER, SERVICE):
            if os.path.exists(f):
                os.remove(f)
        capture(["systemctl", "--user", "daemon-reload"])
        rc, cur = capture(["crontab", "-l"])
        if rc == 0 and CRON_TAG in cur:
            keep = "".join(l + "\n" for l in cur.splitlines() if CRON_TAG not in l)
            subprocess.run(["crontab", "-"], input=keep, text=True, capture_output=True)

    def monthly_scheduled(self):
        if os.path.exists(TIMER):
            return True
        rc, cur = capture(["crontab", "-l"])
        return rc == 0 and CRON_TAG in cur

    # ------------------------------------------------------------------ processes
    def kill_matching(self, pattern, force=False):
        capture(["pkill"] + (["-9"] if force else []) + ["-f", pattern])

    def any_matching(self, pattern):
        return capture(["pgrep", "-f", pattern])[0] == 0

    # ------------------------------------------------------------------ sandbox (bubblewrap)
    def make_sandbox_profile(self, mode, out, workdir, root=None):
        return linux_sandbox.write_profile(mode, out, workdir, root)

    def sandboxed(self, profile, argv, env_vars):
        return linux_sandbox.wrap(profile, argv, env_vars, mode="agent")

    def sandbox_check(self, mode=None, root=None, capture_output=False):
        lines = []
        out = lines.append if capture_output else (lambda s: print(s, flush=True))
        fails = linux_sandbox.check(mode, root, out=out)
        return (fails, "\n".join(lines) + "\n") if capture_output else fails

    def terminal_launch(self):
        """(sandboxed launcher text, older sandboxed variants) for the chat's AI terminal start.sh."""
        return ('HOME="$PWD" nohup bwrap --args 9 9<"$ROOT/sandbox.args" "$ROOT/bin/open-terminal" run', [])

    # ------------------------------------------------------------------ cards (lsblk)
    def removable_disks(self):
        rc, out = capture(["lsblk", "-J", "-b", "-d", "-o", "NAME,SIZE,RM,HOTPLUG,TRAN,MODEL,TYPE,LOG-SEC"])
        if rc != 0:
            return []
        _, root_src = capture(["findmnt", "-no", "SOURCE", "/"])
        _, root_disk = capture(["lsblk", "-no", "PKNAME", root_src.strip()])
        out_ = []
        for d in json.loads(out).get("blockdevices", []):
            if d.get("type") != "disk" or d["name"] == root_disk.strip():
                continue
            if not (d.get("rm") or d.get("hotplug") or d.get("tran") in ("usb", "mmc")):
                continue
            if int(d.get("log-sec") or 512) != 512:
                continue
            dev = "/dev/" + d["name"]
            out_.append({"id": d["name"], "dev": dev, "raw": dev, "size": int(d["size"]),
                         "name": (d.get("model") or d["name"]).strip()})
        return out_

    def unmount_disk(self, disk):
        rc, out = capture(["lsblk", "-lno", "PATH,MOUNTPOINT", disk["dev"]])
        for line in out.splitlines():
            bits = line.split(None, 1)
            if len(bits) == 2 and bits[1].strip():
                capture(["umount", bits[0]])

    def reread_partitions(self, disk):
        capture(["partprobe", disk["dev"]]) if which("partprobe") else capture(["blockdev", "--rereadpt", disk["dev"]])
        capture(["udevadm", "settle"])

    def partition_device(self, disk, num):
        return f"{disk['dev']}{'p' if disk['dev'][-1].isdigit() else ''}{num}"

    def format_exfat(self, part, label):
        rc, out = capture(["mkfs.exfat", "-n", label, part], timeout=600)
        if rc != 0:
            say(out.strip() or "mkfs.exfat failed (sudo apt install exfatprogs)")
        return rc == 0

    def mount_partition(self, part, label):
        m = os.path.join(tempfile.gettempdir(), f"localllm-{label}")
        os.makedirs(m, exist_ok=True)
        uid = os.environ.get("SUDO_UID", str(os.getuid()))
        rc, out = capture(["mount", "-o", f"uid={uid},gid={uid}", part, m])
        return m if rc == 0 else None

    def eject_disk(self, disk):
        self.unmount_disk(disk)
        capture(["sync"])

    def find_volume(self, label):
        rc, out = capture(["findmnt", "-rno", "TARGET", "LABEL=" + label])
        return out.strip().splitlines()[0] if rc == 0 and out.strip() else None

    def external_volumes(self):
        rc, out = capture(["lsblk", "-J", "-b", "-o", "NAME,PATH,MOUNTPOINT,FSTYPE,LABEL,RM,HOTPLUG,TRAN,TYPE,MODEL"])
        if rc != 0:
            return []
        _, root_src = capture(["findmnt", "-no", "SOURCE", "/"])
        vols = []
        for d in json.loads(out).get("blockdevices", []):
            if d.get("type") != "disk" or not (d.get("rm") or d.get("hotplug") or d.get("tran") in ("usb", "mmc")):
                continue
            for p in [d] + d.get("children", []):
                mp = p.get("mountpoint")
                if not mp or p.get("path") == root_src.strip() or mp in ("/", "/boot", "/boot/efi"):
                    continue
                try:
                    usage = shutil.disk_usage(mp)
                except OSError:
                    continue
                vols.append({"mount": mp, "label": p.get("label") or os.path.basename(mp), "fs": p.get("fstype") or "",
                             "disk": d["name"], "size": usage.total, "free": usage.free, "name": (d.get("model") or "").strip()})
        return vols

    def erase_exfat(self, disk, label):
        self.unmount_disk(disk)
        dev = disk["dev"]
        if _sudo(["sgdisk", "-Z", dev]) != 0 or _sudo(["sgdisk", "-n", "1:0:0", "-t", "1:0700", "-c", f"1:{label}", dev]) != 0:
            say("!! couldn't partition the drive (sudo apt install gdisk)")
            return None
        capture(["udevadm", "settle"])
        part = self.partition_device(disk, 1)
        if _sudo(["mkfs.exfat", "-n", label, part]) != 0:
            return None
        capture(["udevadm", "settle"])
        rc, out = capture(["udisksctl", "mount", "-b", part])   # mounts as you, under /media/<you>/<label>
        if rc == 0 and " at " in out:
            return out.strip().rsplit(" at ", 1)[1].rstrip(".")
        return self.mount_partition(part, label)

