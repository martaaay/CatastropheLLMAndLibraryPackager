# Checking it all works

## Docker Compose acceptance

These are **operator-run tests**, not part of unittest discovery. Use a disposable
local project, unused loopback ports and fresh DATA_ROOT. Follow [README](README.md)
for startup. Keep the same checkout, project name, .env and provider flags
through each run. Test overrides too (e.g. CHAT_PORT=13000). Don't point tests
at a shared provider or original archives.

### Online controls

1. Start managed CPU. In Chromium check the panel reports no selection, missing
   embeddings and empty library, not ready. No automatic provisioning. Stop
   managed Ollama temporarily: expect unavailable, not installed/ready; start
   it again. Check a stale host action (same-origin panel request to
   `POST /api/run` with start action and panel token via the page's own client)
   returns 403 and adds no job. Don't copy tokens into commands or evidence.
2. Explicitly provision a small tool-capable chat model and one searchable ZIM.
   Check job progress, retry behavior, and library count after restarting Kiwix.
   Repeat configuration; expect one Offline Assistant. Verify actual generation
   and CPU placement with `docker compose exec ollama ollama ps` during a reply.
   Test embeddings separately: from the panel container POST a short non-private
   input and model `nomic-embed-text` to `http://ollama:11434/api/embed` and
   require a nonempty numeric vector, not just an installed tag.
3. Run this **read-only** check from the repo root (host Python 3 and Docker CLI):

   ```bash
   python3 -B tests/compose/acceptance.py --books 1
   ```

   It uses Compose config and running container metadata, checks Docker port
   bindings, panel readiness and public links, WebUI health and Kiwix's live
   feed. It makes loopback GETs only, never follows redirects or provisions
   anything. Wrong count (try 2 here), missing service, or an unready assistant
   must fail. No inference, browser or network denial is inferred from success.
4. Repeat with NVIDIA and **copies** of staged models and ZIMs, fresh WebUI
   and panel state. Configure installed models, no downloads. For a 70-file
   set use `--books 70`; compare every catalog identifier to the source manifest,
   not just counts. Check GPU placement during inference and verify original
   archive checksums afterward.
5. Separately test the external overlay with a disposable reachable provider.
   Record provider identity and model inventory before and after. Missing tags
   must block setup and pulls must be unavailable. With both tags preinstalled,
   configure, run the check with `--external` and the correct count, and verify
   generation reaches that provider. No managed Ollama container, provider
   lifecycle change or inventory change. Check unrelated providers separately.

### External provider isolation

For a disposable provider on a separate Docker bridge, attach **only** the
gateway to that existing network. Give the provider the network alias
`provider`, use `OLLAMA_URL=http://provider:11434`, and do not publish its
ports. Save this additional override outside the checkout:

```yaml
services:
  gateway:
    networks: [default, upstream]
networks:
  upstream:
    external: true
    name: your-existing-provider-network
```

Append `-f /path/to/override.yaml` after `-f compose.external.yaml` for all
Compose lifecycle commands. Confirm the provider name resolves from the
gateway but not WebUI or the panel. Check streamed chat and embeddings.
On this disposable provider only, attempt model management through WebUI
and the gateway. Expect denial and no corresponding upstream request.
Verify the provider remains running after stopping the application.

### Chromium and offline recreation

Before and after recreation, open chat and library via the panel. Confirm the
sidebar uses the chosen library port. Search Kiwix directly, open a known
article and note a fact. In a new Offline Assistant chat ask for that fact
using the collection by name. Require visible search **and article read**,
then click the citation: localhost, configured port, correct article and
HTTP 200 in DevTools, no container DNS. Compare the answer to the passage;
a working link doesn't prove accuracy. Save a chat and change a persistent
preference before teardown. Afterward renew the session if needed, verify
history, preference and selected model, check that the sidebar returned automatically,
and ask a **different** question with browser caching disabled.

Managed example (for GPU insert `-f compose.gpu.yaml` after `-f compose.yaml`
on every Compose command). Wait for jobs to finish. Removing the project
network is necessary to change its isolation; keep bind data and images:

```bash
docker compose -f compose.yaml down
docker compose -f compose.yaml -f tests/compose/offline.yaml up -d --pull never --no-build
docker compose -f compose.yaml -f tests/compose/offline.yaml ps
```

The overlay makes the default network internal. Verify actual denial too:
use an operator-controlled numeric off-host IP and TCP port known reachable
from the same containers before isolation. Repeat a short connection test
afterward from each service network namespace (e.g. Python
`socket.create_connection((ip, port), timeout=3)` where available).
Require failure while service DNS and internal calls still work. A failed
DNS lookup or unreachable control isn't proof. Check host listeners separately
for wildcard or unexpected publication. This test doesn't isolate the host
browser, block host-local services or constitute an air gap.

**If published ports disappear:** some Docker engines suppress even loopback
publication with `internal: true`. On Linux with host access to the bridge IPs,
optionally use temporary unprivileged systemd socket proxies for this test.
First verify the configured ports are unused. Get each current IP, e.g.:

```bash
docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' \
  "$(docker compose -f compose.yaml -f tests/compose/offline.yaml ps -q panel)"
```

Repeat for webui and kiwix. In separate foreground terminals substitute
the configured browser PORT, corresponding container IP and INTERNAL_PORT:

```text
systemd-socket-activate -l 127.0.0.1:PORT /usr/lib/systemd/systemd-socket-proxyd IP:INTERNAL_PORT
```

Use panel PANEL_PORT → 8899, webui CHAT_PORT → 8080, kiwix LIBRARY_PORT → 8090.
Never proxy Ollama. Keep browser URLs unchanged. Record proxy use separately
from native Docker publication. Stop proxies with Ctrl-C before teardown or
recreation (IPs may change); verify listeners are gone.

Once reachable, run `python3 -B tests/compose/acceptance.py --offline --books 1`
(or the actual count) and repeat Chromium checks. Offline mode additionally
requires one internal network per container and permits missing Docker
bindings, **not** missing HTTP endpoints. To return online, bring the isolated
project down with the same file list and start without the offline overlay.

## Native checks (not Compose)

## Ubuntu 26.04 headless check

Use the [minimal setup](README.md#minimal-headless-setup-ubuntu-2604) instead of the full-library checks below. With all three components off, confirm that the panel opens manually and Python DevDocs is available at http://127.0.0.1:8090.

1. Disconnect external networking, keeping loopback and the local external Ollama service running. Confirm internet access is blocked.
2. Run `bash stop.sh`, then `bash start.sh --no-browser` and `bash status.sh`.
3. Open http://127.0.0.1:3000 manually. In a fresh Offline Assistant chat, ask it to read the Python DevDocs article on `itertools` and explain the `strict` option for `batched`. Follow the citation to the local article and compare the answer with the text. Search alone can miss version details.

**Scope of verification:** A clean headless Ubuntu 26.04 setup used existing Ollama models and one ZIM. No coding or desktop installation or Open Terminal install request was observed. A repeat setup used cached downloads. After a loopback-only restart, chat returned a working local citation in Chromium (HTTP 200); embeddings had 768 dimensions. All eight panel selections survived save and reload. This did not test a desktop session or running the coding agent.

**Native Ubuntu chat terminal:** In a disposable home on a sandbox-capable system, start online with default choices. Check that the panel reports a verified sandbox, there is one packager machine, and a chat terminal command can write a marker in `workspace/` but cannot read a private home file. Stop services, disconnect, restart and check the marker. Disable the terminal and start services again: its health route must return 404, while chat, the workspace and unrelated machines survive. Re-enable offline and repeat the workspace test. Repeat with Bubblewrap unavailable: the terminal must stay unavailable, with chat still working. Never relax the sandbox to make this pass.

Start with the terminal explicitly off in a separate empty home. Check that no machine or Open Terminal installation appears. On an installation with a pre-existing packager machine, verify ownership before enabling or disabling it; a machine disabled independently must remain disabled.

---

The following checks assume a full library and the corresponding optional tools.

## 1. Start it (Wi-Fi ON the first time after any update)
    cd ~/Projects/LocalLLM && bash stop.sh && bash start.sh
Look for:
- `Library: http://localhost:8090  (36 collections)`
- a progress bar for the chat starting up, ending at `100%  Chat is ready` (20 s to a few minutes; longer when it's updating)
- `✓ library tool installed` (or `up to date`)
- `✓ Offline Assistant created` (or `updated`)
Any line starting with `!!` means something needs attention.
The chat opens at http://localhost:3000. If it's blank, wait a minute and refresh.

## 2. Go offline
Turn Wi-Fi off (and unplug Ethernet). Everything below must still work.

## 3. Library check (no AI)
Open http://localhost:8090 – you should see tiles for Wikipedia, Stack Overflow, DevDocs…
Search Wikipedia for "Hoboken" and open the article. This proves the library itself is served offline.

## 4. AI + library check
In the chat, "Offline Assistant" should already be selected (top-left). Start a new chat and ask:

    What was the population of Hoboken, New Jersey at the 2020 census, and when was it incorporated?

Look for:
- status lines while it works: "Searching offline library (Wikipedia)…", "Reading 'Hoboken, New Jersey'"
- a sources/citations chip under the answer; clicking it shows a localhost:8090 link
- numbers that match the article you opened in step 3

## 5. Prove the library made the difference
Switch the model to plain `qwen4:35b-a3b` and ask the same question. It answers from memory only:
no "Searching…" lines, no sources, and often vaguer or wrong details.

## 6. Coding check
Back on Offline Assistant:

    Search Stack Overflow: how do I fix "error: externally-managed-environment" when running pip on macOS?

Look for "Searching offline library (Stack Overflow)…" and links to real Stack Overflow threads on localhost:8090.
Then: `Using the Python devdocs, what does pathlib.Path.glob return?` – should search "DevDocs Python".

## 6b. Documents check
Ask: `What does Where There Is No Doctor say about making water safe to drink?`
Look for a search of the Offline Documents collection and a citation to a "Where There Is No Doctor" PDF.

## 7. Speed check (optional)
In Terminal: `ollama ps` while it answers – the model should show "100% GPU".

## 8. Offline coding (Wi-Fi off)
- `bash sandbox-check.sh` -> every line ✓ (it tries to read your SSH keys, write to your home folder, reach the internet… and must be blocked).
- `bash code.sh` -> OpenCode opens in workspace/. Ask: `Create hello.py that prints the first 10 primes, then run it.` It should ask before writing and before running.
- In the chat, pick the **This Mac** machine and ask: `Run ls ~/Documents` -> must fail (blocked), and `Create test.txt in the current folder` -> works (lands in workspace/).

## 9. Offline software (Wi-Fi off, after downloading the Python bundles in the Software tab)
Menu bar icon > **Terminal for Offline Installs**. In that window: `cd /tmp && python3 -m venv t && . t/bin/activate && pip install requests`
should install from the local copy. Ask the Offline Assistant "how do I install a Python package with no internet?": it should point you to that Terminal.

## If something's off
- No "Searching…" lines: make sure Offline Assistant is the selected model, then re-run start.sh.
- "offline library is not reachable": the library server isn't running – re-run start.sh.
- Logs: logs/configure.log (connections), logs/webui.log (chat), logs/kiwix.log (library).
