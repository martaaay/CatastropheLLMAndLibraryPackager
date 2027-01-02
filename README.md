# BUNKR - Catastrophe LLM & Library Packager ("Offline LLM + Data")

Offline AI chat and coding plus a ~300 GB offline library (Wikipedia, Stack Overflow, medical, water, repair,
farming, chemistry, preparedness PDFs, an offline software library) that keeps working with no internet.
Runs on a **Mac (Apple Silicon)** or an **Ubuntu PC** (NVIDIA recommended), and can be packed onto a **USB SSD**
that boots a PC straight into it or carries everything to install elsewhere.

## Docker Compose: chat and ZIM library only

An alternative to native setup below, verified only on **x86_64 Linux**.
Use Docker Engine and a current Compose v2 plugin (including `!reset` for external mode).
No host Python or native install scripts are needed to run it. This is a
**single-user, no-auth** application: anyone with access to these ports can use
it. Use a trusted machine, keep ports on loopback and don't expose them to the LAN.
No terminal, desktop helpers, coding setup or software installation in this mode.

### First start (online)

From the checkout, choose your settings **before** starting:

```bash
# Optional: copy only if you don't already have a .env
cp -n .env.example .env
# Edit .env for storage, numeric IDs and free ports, then:
docker compose up -d
docker compose ps
```

The first run builds images and pulls managed Ollama. The default is CPU;
**no inference until provisioned**. It doesn't fetch the model set or library.
Allow time for WebUI startup and check free disk and memory before downloading.

| Browser endpoint | Default in .env |
|---|---|
| [Control panel](http://127.0.0.1:8899) | `PANEL_PORT=8899` |
| [Chat](http://localhost:3000) | `CHAT_PORT=3000` |
| [Library](http://localhost:8090) | `LIBRARY_PORT=8090` |

Choose distinct unused ports (e.g. `CHAT_PORT=13000` if 3000 is busy);
don't stop another application. Substitute those ports throughout. Use the exact
local URLs, not a machine name or different proxy port: panel Host and Origin,
chat origin, links, sidebar and citations depend on them. Recreate with
`docker compose up -d`, reload the panel and reconfigure after port changes.
Old chat links may retain old ports. Ollama has no published port.

1. In the panel enter a chat tag (e.g. `qwen3:4b`) and choose **Download missing
   models & configure**. This includes `nomic-embed-text`. If both are installed,
   select the chat model and **Configure with installed models** instead.
   Watch progress and wait for **Assistant ready**. Use a tool-capable model
   with enough memory for library queries. Managed context defaults to 16384
   tokens; lowering `OLLAMA_CONTEXT_LENGTH` saves memory but may truncate sources.
2. Check the selection and sizes before **Download selected**. Start small.
   Retry interrupted transfers in the panel. Unchecking doesn't delete files.
   After changes run `docker compose restart kiwix` and wait for **Kiwix ready**
   with the expected count. An empty library is valid but cannot answer searches.
3. Open chat and choose **Offline Assistant**. After a WebUI restart refresh
   or renew the login/session (the signing key is ephemeral). The library
   sidebar link is restored at startup. Persistent third-party
   secrets, OAuth and tool valve credentials are unsupported. Don't put secrets
   in settings, .env, URLs or commands.

### Choose one provider

Use the same file list for **all** Compose commands, including restart and down.

- CPU: plain `docker compose up -d`.
- NVIDIA: `docker compose -f compose.yaml -f compose.gpu.yaml up -d`.
  Requires working drivers and NVIDIA Container Toolkit. If device allocation
  fails, fix the runtime or explicitly return to CPU. Check placement during
  generation with `docker compose -f compose.yaml -f compose.gpu.yaml exec ollama ollama ps`.
- External: set `OLLAMA_URL` in .env to a trusted HTTP(S) origin reachable
  from the **gateway** container, e.g. `http://provider:11434` if that name
  resolves there. Container localhost isn't your host. Preinstall both tags
  on the provider. Prompts and retrieved passages go to that provider.
  Run `docker compose -f compose.yaml -f compose.external.yaml up -d`.
  This replaces managed Ollama with an unpublished gateway. Both the panel
  and WebUI use `http://gateway:11434`. It permits model discovery, inference
  and embeddings, not model management. It doesn't prevent an administrator
  from configuring a different connection. Restrict provider access to the
  gateway at the network boundary too (see [testing](TESTING.md#external-provider-isolation)).
  Don't publish an unauthenticated provider to the LAN.

  Use a separate project and data root when switching providers. A persisted
  WebUI connection that bypasses the gateway blocks configuration. Check saved
  chat and embedding URLs rather than deleting state. Changing only the upstream
  URL keeps the same gateway address: verify the provider and models before use.

### Storage and recovery

`DATA_ROOT` defaults to `./data`. Keep it private and outside version control.
Use positive `APP_UID` and `APP_GID` (defaults 1000; see `id -u`, `id -g`).
On standard Docker, fresh empty root-owned writable mounts are initialized
for those IDs; parent directories may stay root-owned. For imports, precreate
as described in [.env.example](.env.example). Check actual file and directory
permissions; don't recursively change ownership of existing archives.

- `library/`: writable by panel, read-only to Kiwix. Import copies of complete
  regular `.zim` files directly here, not links. `documents/` and `software/`
  are read-only panel mounts, not automatic imports.
- `models/`: managed Ollama model store (blobs and manifests); may be root-owned.
- `webui/`, `state/panel/`, `state/webui-static/`: writable chat history,
  configuration, selections and shared assets. Back up the whole root while stopped.

Use `docker compose ps -a` to diagnose startup and inspect service logs locally
for mount or readiness errors. Use `docker compose stop` to pause or
`docker compose down` to remove containers and the project network, not the
bind-mounted data. With the same project name, cached images and prepared data,
start offline with `docker compose up -d --pull never --no-build`. These flags
don't block egress. A checkout and data alone aren't enough on a new machine:
stage all runtime images including locally built tags and the exact Ollama
digest, verify references on the destination, and transfer data separately.
See [Compose acceptance](TESTING.md#docker-compose-acceptance) for isolation tests.

## Native installation (not Compose)

| Piece | What | Where |
|---|---|---|
| Ollama | Runs the AI models on your GPU | http://localhost:11434 |
| Open WebUI | Chat, with the offline library and your documents connected | http://localhost:3000 |
| kiwix-serve | Offline Wikipedia, Stack Overflow, DevDocs… | http://localhost:8090 |
| Control panel | Setup, library, software, models, AI folders, drives | http://127.0.0.1:8899 |

## Get started
For Ubuntu without coding, the AI terminal or a desktop, [choose components before setup](#ubuntu-optional-components).
```bash
git clone https://github.com/martaaay/CatastropheLLMAndLibraryPackager.git LocalLLM
cd LocalLLM
bash panel.sh        # opens the control panel; then Setup > Run full setup
# or, all in the terminal:   bash install.sh        (add --no-library to skip the big library download)
```
Setup needs internet once (apps, ~60 GB of models, the library you pick). After that everything works offline.
Your chats, library, documents and settings stay in the folder and are ignored by git (see `.gitignore`).

## Menu bar / tray icon
On a Mac, setup builds **LocalLLM.app** (the "Offline LLM + Data" icon next to the clock); on Ubuntu with desktop integration enabled, a tray icon.
It keeps the chat, library and control panel running in the background, shows their status, and opens each one.

## Control panel (easiest)
Double-click **Control Panel.command** on a Mac (or `bash panel.sh`). Opens http://127.0.0.1:8899 with: status of every
part, setup steps, library picker (download / update / remove per collection), software, models, documents, AI
folders, drives, and live task logs. Only reachable from this computer; actions need a per-session secret token.

## First time, step by step (what install.sh does)
1. `bash setup.sh` – apps + models (~60 GB)
2. `nohup bash download-library.sh >/dev/null 2>&1 &` – library (~250-300 GB, background, resumable)
3. `bash status.sh` – check progress any time

## Daily use (offline)
- `bash start.sh` / `bash stop.sh`
- Terminal chat: `ollama run qwen4:35b-a3b`
- Coding tools: OpenAI-compatible endpoint `http://localhost:11434/v1` (any API key)

## Models
Setup detects this computer's graphics memory and recommends models that fit. To choose yourself, open the
control panel's **Models** tab (before or after setup):
- **This computer:** pick a chat and a coding model from the ones that should fit.
- **Other computers:** add any you want to support, such as "NVIDIA 12 GB" or "Mac, 32 GB", or type in the memory.
  A boot drive carries the models for all of them without duplicates, and each PC uses the ones that suit it.

With none added, a drive carries the models for 24 GB and 8-12 GB NVIDIA cards. Whether a model fits is an estimate
(file size plus room for a conversation), not a speed or quality test. In a terminal:

```bash
bash core/run.sh models                     # what fits this computer
bash core/run.sh models nvidia-12           # what fits another one (also mac-32, cpu-16, ...)
bash core/run.sh models support nvidia-8 nvidia-24
bash core/run.sh models get --main gemma4:12b   # download and use; also gets those for "support"
```

Every computer also gets `qwen2.5-coder:1.5b` (editor autocomplete) and `nomic-embed-text` (document search).
Context window is 64K.

### Ubuntu: optional components

In the panel, open **Setup → Optional components**, then **Save choices**. Saving changes future runs, not active sessions. It doesn't install or uninstall software. Check **Observed** and the next action, not just the requested switch.

- **Coding (default on):** Off blocks coding setup and launch and skips coder and autocomplete downloads. Chat and embedding models remain available. To use coding again, enable it and rerun **Apps and AI models** (`bash setup.sh --skip-coding`) to install bubblewrap before running `bash setup-coding.sh`. If you use external Ollama, you must provide the configured coder model on that server; setup won't pull it. `--skip-coding` only skips coding for one run; it doesn't control the AI terminal.
- **AI terminal in chat (default on):** Start services online once. On native Ubuntu, the packager installs Open Terminal 0.19.4 with uv and checks the Bubblewrap sandbox before starting it. It uses the managed-machine APIs in Open WebUI 0.14.3, so native Ubuntu pins that release. Start services again after changing the switch and check **Activity**. Off keeps the files and workspace. If installation or verification fails, chat remains available without the terminal. After a minimal install, rerun `bash setup.sh --skip-coding` to install Bubblewrap before retrying. The standalone offline install shell is separate.
- **Desktop (default on):** Off skips tray-only packages, launcher and autostart registration, tray startup and automatic browser opening. Restart to apply. Existing entries stay in place. To enable desktop integration, turn it on, run setup and sign in again.

The panel saves `components.json` in `LOCALLLM_STATE` (default: project root), separate from `settings.json`. A missing file or omitted key uses the defaults above. Use only the three keys shown below with JSON booleans; invalid files block setup and startup.

#### Minimal headless setup (Ubuntu 26.04)

Start online in a fresh checkout with the default state directory. Use the [existing Ollama service](#ubuntu-use-an-existing-ollama-service) instructions below: run Ollama locally with `qwen2.5:14b` and `nomic-embed-text` already installed. Before setup, create these files in the project root. If any already exist, review them first; don't overwrite existing settings or library selections.

`components.json`:
```json
{"coding":false,"terminal":false,"desktop":false}
```

`external-ollama.json`:
```json
{"main":"qwen2.5:14b"}
```

`library-selection.txt` (one Python DevDocs collection):
```text
devdocs|devdocs_en_python_
```

From the project root, run each command in order, checking for errors before continuing:

```bash
bash setup.sh --skip-coding
bash download-library.sh --items-file "$PWD/library-selection.txt"
bash panel.sh --background
bash start.sh --no-browser
bash status.sh
```

Open the [panel](http://127.0.0.1:8899) and [chat](http://127.0.0.1:3000) manually. See [the offline check](TESTING.md#ubuntu-2604-headless-check) for what was verified.

### Ubuntu: use an existing Ollama service

By default LocalLLM manages Ollama. To opt out **before setup**, put a file named
`external-ollama.json` in the LocalLLM directory (or in `LOCALLLM_STATE` if set):

```json
{"main":"qwen2.5:14b"}
```

Choose an installed, tool-capable chat model. Start Ollama yourself on
`127.0.0.1:11434` with that model and `nomic-embed-text` installed. A missing
tag suffix means `:latest`. Run `bash setup.sh --skip-coding`, then
`bash start.sh`. No Ollama CLI is needed. Setup still installs other prerequisites.
Coding requires its own configured coder model to be installed separately.

Set the context window on your external Ollama service. With `qwen2.5:14b`,
a 32768-token window worked for offline library searches; 4096 tokens truncated
the prompt. LocalLLM doesn't adjust the service for you.

Saved Open WebUI settings can override the launch environment. If startup can't
verify the connection, it exits without opening a browser or rewriting settings.
Open `http://127.0.0.1:3000` manually and check **Admin Settings → Connections**.
Enable Ollama with exactly one URL, `http://127.0.0.1:11434` (or `localhost`
on the same port), without custom connection overrides. Save and rerun
`bash start.sh`. If the settings already match, check that your WebUI version
supports the authenticated `GET /ollama/config` endpoint.

Setup, start and status report an invalid selection, an unreachable `/api/tags`
endpoint or missing models instead of installing anything to fix Ollama.
The panel's Models tab is read-only; sync updates the library only. Card tools
won't fetch missing models or import models into the local store. LocalLLM
doesn't change your managed `models.json` selection. Stop chat and the panel
before switching modes; removing the file restores managed behavior.

Use the **same state directory for every invocation**, including the panel.
With a custom state directory, use `bash panel.sh` and `bash sync.sh` from
that environment; desktop launcher installation and enabling monthly sync
are skipped or refused because they don't inherit that directory. Disable
any existing unscoped timer and avoid old launchers before opting in.

## Keeping it up to date
- `bash sync.sh` – only fetches collections with a newer release; updates models.
- The control panel checks daily for newer releases (badge in the panel and menu bar, optional notification); nothing downloads by itself.
- Automatic monthly downloads are **off by default**: tick *Download updates automatically each month* in the panel (or run `bash install-monthly-sync.sh`).
- ZIM files can't be patched; an update re-downloads that one file. The old copy stays until the new one finishes.

## AI + offline library
`start.sh` connects them automatically every time it runs (via `configure-webui.py`):
- installs/updates the **Offline Library (Kiwix)** tool (`kiwix_library_tool.py`)
- creates/updates the **Offline Assistant** model (base: qwen4:35b-a3b, instructions in `offline-assistant-prompt.txt`, tool on, native tool calling) and makes it the default
Edit either file and re-run `start.sh` to apply changes. Log: `logs/configure.log`.
- adds an **Offline Library** link to the chat sidebar (`webui-sidebar-link.js`)
Both servers only listen on this Mac (127.0.0.1).

## Reference documents (PDFs)
- `bash get-documents.sh` – downloads Where There Is No Doctor, A Community Guide to Environmental Health (Hesperian), and US Army first aid / survival / field-water manuals into `documents/`.
- Put any other PDFs (equipment manuals, etc.) anywhere in `documents/`.
- `start.sh` loads everything in `documents/` into the chat's **Offline Documents** collection, which the Offline Assistant searches. Only new files are added.

## Software library (offline installers and packages)
Control panel > **Software**: 25 bundles (build tools, Python + packages for Mac and Raspberry Pi, Node/npm + web libraries,
PostgreSQL/SQLite/DuckDB/Valkey/Mosquitto, Raspberry Pi Imager + OS images + Pico SDK + an offline apt repo, arduino-cli + Arduino IDE +
board cores + popular libraries, KiCad, VS Code + extensions). Stored in `software/`; CLI: `software/manage.py fetch|remove|install|status`.
- To install from the offline copies: menu bar icon > **Terminal for Offline Installs** (or double-click
  `offline-terminal.command`, or `source software/offline-env.sh` in any Terminal). Only that window is affected.
- The chat's Offline Assistant knows about this and tells you when it's relevant; the AI terminal and coding agent use it automatically.
- **Share with my network** (off by default) serves `software/` read-only so Pis can `apt install`/`pip install` from this Mac.
- The AI terminal and coding agent can read (not change) `software/`.

### Ubuntu x86_64 Python bundles

Fetch `python-runtimes` first, then a bundle such as `py-hardware`. On Ubuntu
x86_64 the downloader uses each standalone CPython (3.11, 3.12, 3.13) to
resolve dependencies and build wheels online, preferring binaries. Use a
disposable builder with a storage quota and the same Ubuntu release as the
destination. Source builds execute package code; a venv is not a sandbox.
Have `build-essential` and `pkg-config` available; some releases also need
development headers, Rust or other package-specific tools.

Each bundle must install from wheels alone and pass `pip check` in a fresh
venv per version. To repeat offline in an activated matching venv, run
`python -m pip install --no-index --only-binary=:all: --find-links software/python/wheels -r software/python/py-hardware.txt`.
This checks dependency metadata, not hardware, shared libraries, or compatibility
between bundles. Native wheels may not work on older systems. The generated
requirements limit `rpi-lgpio` to ARM Linux. Mac and Pi cross-downloads
remain best effort and may need source builds; they are not install-tested.

## Offline coding
- One-time, online: `bash setup-coding.sh` installs and primes OpenCode and runs the sandbox self-test. On Mac it also installs and sandboxes the chat's AI terminal. On Ubuntu the [AI terminal has its own switch](#ubuntu-optional-components).
- Coding agent: `bash code.sh` (works in `workspace/`) or `bash code.sh ~/Projects/my-app`.
- Mac chat terminal: pick the **This Mac** machine in the chat; it starts in `workspace/`.
- Containment details: `sandbox/README.md`. Re-check any time: `bash sandbox-check.sh`.

## For a friend
Copy this folder (without `library/`, `webui-data/`, `webui-static/`, `logs/`, `documents/`, `workspace/`) and run `bash install.sh`.

## Linux (Ubuntu)
The bundled Node.js runtime needs `libatomic.so.1`. If missing, install it before setup with
`sudo apt install libatomic1`.

Same setup on an Ubuntu 24.04 PC: `bash install.sh` (asks for your password for system packages and
Ollama). An NVIDIA graphics card makes the AI fast; setup picks models that fit its memory (24 GB cards
get the 30B models, 8-12 GB cards 8B/7B). Desktop integration is optional; see [Ubuntu components](#ubuntu-optional-components). The AI sandbox uses bubblewrap (see `sandbox/README.md`).

### Fetching offline Ubuntu packages

Choose the **destination**, not the downloader. Ubuntu APT bundles target amd64.
Fetch, status and remove default to **24.04 (Noble)** for the native bootable USB,
even on a 26.04 downloader. Set `LOCALLLM_UBUNTU_TARGET=24.04` or
`LOCALLLM_UBUNTU_TARGET=26.04` (Resolute). For example, without sudo:

```sh
LOCALLLM_UBUNTU_TARGET=26.04 python3 software/manage.py fetch postgres cad-apps
LOCALLLM_UBUNTU_TARGET=26.04 python3 software/manage.py status
LOCALLLM_UBUNTU_TARGET=26.04 ./panel.sh
```

Start a fresh panel with that environment (an already-running panel keeps its
setting), including on the destination so the matching Install buttons appear.
For CLI install on the destination, run `python3 software/manage.py install postgres`.
Install checks /etc/os-release and dpkg architecture; leave the variable unset or
set it to the matching release. Unsupported hosts, mismatches and missing or
incorrect repository markers are refused before sudo. Re-fetch unversioned
repositories; they are never used for installation.

For fetching, use an Ubuntu amd64 machine.
This needs `apt-get`, the Ubuntu archive keyring, CA certificates, `curl` and `dpkg-deb`.
Set `https_proxy` (or `http_proxy` as fallback) if required. A single invocation shares
temporary lists and verified downloads across bundles; allow spare space in `TMPDIR`.
APT solves against the selected release's signed base, updates and security indexes with an empty installed
package list. Each bundle includes Essential packages and their dependencies so APT can upgrade
installed base tools that require exact library versions. Only the requested packages are named
at install time. The bundle omits optional recommendations and translation indexes.
A failed solve or checksum check leaves the previous `software/ubuntu/RELEASE-amd64/ID/`
intact. Retry the command to refresh the indexes. Removing a release leaves
other releases' repositories and shared apps they use in place.

Neither release offers picotool or FreeCAD in main + universe. The Arduino CLI
bundle includes avrdude, dfu-util, stlink-tools and openocd from APT, **not picotool**.
The CAD bundle includes OpenSCAD and LibreCAD, **not FreeCAD**. PostgreSQL extensions
use version 16 on Noble and 18 on Resolute.

## LocalLLM drive (carry it, install from it, or boot a PC)
Control panel > Setup > *LocalLLM drive*:
- **Copy everything onto a drive**: copies LocalLLM, the library, documents, software and models onto a plugged-in
  drive (nothing erased; re-run to update). For carrying it or installing on other computers.
- **Build + Write a boot drive**: makes the drive boot a PC with an NVIDIA RTX card straight into the offline AI
  and library. The drive's spare space becomes a Linux work area holding your home folder when booted
  (`~/Projects`, the AI workspace, chats, caches). Details: `bootcard/README.md`.

### Choosing a drive for LocalLLM (as of December 2026)
**Get a 1 TB portable USB SSD.** It's the best fit for both carrying LocalLLM around and booting a PC from it.

| What you need | Why |
|---|---|
| **1 TB** (not 512 GB) | Today's set is ~440-455 GB (system ~34 GB, library ~320 GB, software ~35-50 GB, models ~50 GB). 512 GB fits with little room to grow; 1 TB leaves room for updates and bigger models. |
| **Portable SSD, ~1,000 MB/s, USB-C** | ~10x faster than a micro SD card in practice: a 19 GB AI model loads in ~20 s instead of 3-4 min; booting and the first chat start are much quicker. |
| Standard **10 Gbps USB 3.2 Gen 2** is enough | Most PCs' USB ports run at 10 Gbps, so faster "2,000" or "4,000 MB/s" drives (USB 3.2 2x2, USB4) usually run at the same ~1,000 MB/s. They only pay off on USB4/Thunderbolt ports (like a recent Mac). |

**Good examples** (all ~1,000 MB/s, 1 TB; prices seen in December 2026, which moved a lot this year because of a flash-memory shortage):
- Crucial X9 Pro 1 TB (model CT1000X9PROSSD9): ~$120-170; water/dust resistant, 5-year warranty.
- SanDisk 1 TB Portable SSD (the ~1,000 MB/s model): ~$160.
- Lexar SL300 1 TB: ~$155.
- Samsung T7 1 TB: ~$180-230.

**Skip:** "portable drive" models rated ~600 MB/s (easy to confuse with the SSDs above); spinning hard drives (far too slow
for booting); the expensive USB4 drives (e.g. Samsung P7) unless your PCs have USB4/Thunderbolt ports.

**If it must be a micro SD card:** get an **A2**-rated card from a known brand (e.g. SanDisk Extreme 512 GB, ~$120), not A1.
Use it in a USB 3 reader. Ignore "180-280 MB/s" claims: those need the brand's own reader; in ordinary readers almost every
card runs at ~90-100 MB/s. Avoid FAT32 sticks/cards (they can't hold files over 4 GB).

**Before using any new drive:** check it really has its full capacity (cheap fakes report more space than they have): the free tools
F3 (Mac/Linux) or H2testw (Windows) test this. Then, in the control panel, *Setup > LocalLLM drive*: **Erase a drive as exFAT…**
and **Copy here** (carry/install), or **Build** + **Write a boot drive** (boot a PC).

**Booting from it:** plug it into a fast port (USB-C or blue USB 3, ideally marked 10 Gbps), press the PC's boot-menu key at power-on
(F12/F11/F8/Esc) and pick "UEFI: <drive name>". Turn off Secure Boot if the PC refuses. Macs can't boot it, but can read and update it.

## CAD and 3D printing
Software tab > *CAD & 3D printing*: FreeCAD (Mac only), OpenSCAD, LibreCAD, Blender, Python CAD packages,
slicers (Bambu Studio, OrcaSlicer, PrusaSlicer, Cura), an offline copy of Bambu's network plugin,
OctoPrint and Klipper/Mainsail/Fluidd. Bambu printers print with no internet in **LAN Only** mode
(printer settings > LAN Only; enter the printer's access code in Bambu Studio/OrcaSlicer). The slicer
needs Bambu's network plugin, which it downloads the first time: open Bambu Studio once while online
and connect to the printer, then click Refresh on the plugin bundle so a reset computer can restore it.
SD-card printing always works.

## How it's organized (for tinkering)
All the logic is in Python under `core/` (standard library only), run by the uv-managed Python 3.11.
The `.sh` scripts are one-line wrappers around `core/run.sh <command>` (`python localllm.py --help` lists the commands),
and the control panel calls the same code. Everything OS-specific is in `core/platform/` (`macos.py` today;
`linux.py` (Ubuntu) and `windows.py` (next)). The macOS sandbox rules stay in `sandbox/`.

