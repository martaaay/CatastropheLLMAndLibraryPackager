#!/usr/bin/python3
"""Linux tray icon for LocalLLM ("Offline LLM + Data"). Runs with the system Python (python3-gi +
gir1.2-ayatanaappindicator3-0.1). Starts the control panel and the services in the background, shows
their status, and opens the chat, library and control panel."""
import os
import subprocess
import sys
import threading
import urllib.request

DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, DIR)
from core import components

try:
    if not components.load()["desktop"]:
        sys.exit(0)
except components.ComponentError as exc:
    sys.exit(str(exc))

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3 as AI  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

LOG = open(os.path.join(DIR, "logs", "tray.log"), "a") if os.path.isdir(os.path.join(DIR, "logs")) else subprocess.DEVNULL


def up(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.status < 400
    except Exception:
        return False


def sh(script, *args):
    return subprocess.Popen(["/bin/bash", os.path.join(DIR, script), *args], stdout=LOG, stderr=LOG,
                            stdin=subprocess.DEVNULL, start_new_session=True,
                            env=dict(os.environ, LOCALLLM_NO_BROWSER="1"))


def xdg(url):
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Tray:
    def __init__(self):
        self.ind = AI.Indicator.new("localllm", os.path.join(DIR, "menubar", "icon-symbolic.svg"),
                                    AI.IndicatorCategory.APPLICATION_STATUS)
        self.ind.set_status(AI.IndicatorStatus.ACTIVE)
        self.ind.set_title("Offline LLM + Data")
        m = Gtk.Menu()

        def item(label, fn=None, sensitive=True):
            it = Gtk.MenuItem(label=label)
            it.set_sensitive(sensitive)
            if fn:
                it.connect("activate", lambda *_: fn())
            m.append(it)
            return it

        hdr = item("Offline LLM + Data", sensitive=False)
        hdr.get_child().set_markup("<b>Offline LLM + Data</b>")
        m.append(Gtk.SeparatorMenuItem())
        self.chat = item("Chat: checking…", sensitive=False)
        self.lib = item("Library: checking…", sensitive=False)
        self.ai = item("AI engine: checking…", sensitive=False)
        m.append(Gtk.SeparatorMenuItem())
        item("Open Chat", lambda: self.open_service("http://127.0.0.1:3000/health", "http://localhost:3000"))
        item("Open Library", lambda: self.open_service("http://127.0.0.1:8090/", "http://localhost:8090"))
        item("Open Control Panel", lambda: sh("panel.sh"))
        m.append(Gtk.SeparatorMenuItem())
        item("Code in Workspace…", lambda: subprocess.Popen(["/bin/bash", os.path.join(DIR, "core", "run.sh"), "open-code"]))
        item("Terminal for Offline Installs", lambda: subprocess.Popen(["/bin/bash", os.path.join(DIR, "core", "run.sh"), "terminal"]))
        item("Choose Folders for the AI…", lambda: xdg("http://127.0.0.1:8899/#folders") if up("http://127.0.0.1:8899/api/ping") else sh("panel.sh"))
        m.append(Gtk.SeparatorMenuItem())
        self.toggle = item("Stop Services", self.toggle_services)
        m.append(Gtk.SeparatorMenuItem())
        item("Quit (keep services running)", Gtk.main_quit)
        item("Stop Services and Quit", lambda: (sh("stop.sh").wait(), Gtk.main_quit()))
        m.show_all()
        self.ind.set_menu(m)
        sh("panel.sh", "--background")
        if os.environ.get("LOCALLLM_OPEN_CHAT_ON_START"):   # the boot card: open the chat once it's up
            self.open_service("http://127.0.0.1:3000/health", "http://localhost:3000")
        else:
            sh("start.sh")
        self.refresh()
        GLib.timeout_add_seconds(15, self.refresh)

    def refresh(self):
        def work():
            st = (up("http://127.0.0.1:3000/health"), up("http://127.0.0.1:8090/"), up("http://127.0.0.1:11434/api/version"))
            GLib.idle_add(self.show, *st)
        threading.Thread(target=work, daemon=True).start()
        return True

    def show(self, chat, lib, ai):
        self.chat.set_label("Chat: running" if chat else "Chat: stopped")
        self.lib.set_label("Library: running" if lib else "Library: stopped")
        self.ai.set_label("AI engine: running" if ai else "AI engine: stopped")
        self.running = chat or lib
        self.toggle.set_label("Stop Services" if self.running else "Start Services")
        return False

    def open_service(self, probe, url):
        if up(probe):
            xdg(url)
            return
        sh("start.sh")

        def wait(n=[90]):
            if up(probe):
                xdg(url)
                return False
            n[0] -= 1
            return n[0] > 0
        GLib.timeout_add_seconds(2, wait)

    def toggle_services(self):
        sh("stop.sh" if getattr(self, "running", True) else "start.sh")
        GLib.timeout_add_seconds(5, lambda: (self.refresh(), False)[1])


if __name__ == "__main__":
    Tray()
    Gtk.main()
