#!/bin/bash
# Opens the LocalLLM Control Panel (http://127.0.0.1:8899) in your browser.
# First run on a new Mac: installs Homebrew and uv if needed (Homebrew asks for your password).
#   --background   start without opening the browser (the menu bar app uses this)
. "$(cd "$(dirname "$0")" && pwd -P)/core/bootstrap.sh"
PORT="${PANEL_PORT:-8899}"
BG=0; [ "${1:-}" = "--background" ] && BG=1
DESKTOP=$(ll_check_components panel) || exit 1
[ "$DESKTOP" = 1 ] || BG=1
mkdir -p "$LL_DIR/logs"
open_url() { [ $BG = 1 ] && return 0; if command -v open >/dev/null; then open "$1"; else xdg-open "$1" >/dev/null 2>&1; fi; }

if curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/api/ping"; then open_url "http://127.0.0.1:$PORT/"; exit 0; fi
ll_need_uv $BG || exit 1
nohup bash -c '. "$1/core/bootstrap.sh"; ll_uv_run "$1/panel/server.py"' _ "$LL_DIR" >> "$LL_DIR/logs/panel.log" 2>&1 &
for i in $(seq 1 40); do curl -s -m 1 -o /dev/null "http://127.0.0.1:$PORT/api/ping" && break; sleep 0.5; done
if curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/api/ping"; then
  echo "Control panel: http://127.0.0.1:$PORT/  (stop it with: pkill -f panel/server.py)"
  open_url "http://127.0.0.1:$PORT/"
else
  echo "!! The control panel didn't start. See $LL_DIR/logs/panel.log"; tail -20 "$LL_DIR/logs/panel.log"; exit 1
fi
