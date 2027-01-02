# Sourced by the scripts: finds (or installs, first time only) uv, which supplies the Python that
# runs LocalLLM. Nothing else on the computer is changed.
LL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
[ -x /opt/homebrew/bin/brew ] && eval "$(/opt/homebrew/bin/brew shellenv)"
export PATH="$LL_DIR/bin:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.opencode/bin:$PATH"

# Ubuntu supplies Python 3; check state before uv can install anything.
ll_check_components() {
  if [ "$(uname)" != Linux ]; then echo 1; return; fi
  python3 -I -c '
import sys
sys.path.insert(0, sys.argv[1])
from core.cli import component_choices, components
try:
    print(int(component_choices(sys.argv[2])["desktop"]))
except components.ComponentError as exc:
    sys.exit(str(exc))
' "$LL_DIR" "$1"
}

ll_need_uv() {   # $1 = 1 when nobody's at the keyboard (can't answer a password prompt)
  command -v uv >/dev/null && return 0
  if [ "$(uname)" = Darwin ]; then
    if ! command -v brew >/dev/null; then
      [ "${1:-0}" = 1 ] && { echo "uv missing; run panel.sh or install.sh from Terminal once"; return 1; }
      echo "First-time setup: installing Homebrew (it will ask for your Mac password)…"
      /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || return 1
      eval "$(/opt/homebrew/bin/brew shellenv)"
    fi
    brew install uv || return 1
  else
    curl -LsSf https://astral.sh/uv/install.sh | sh || return 1
  fi
  command -v uv >/dev/null
}

# Python 3.11 (managed by uv). --offline once it's installed, so this works with no internet.
ll_uv_run() {
  local off=""; uv python find 3.11 >/dev/null 2>&1 && off="--offline"
  if [ -n "${LL_EXEC:-}" ]; then exec uv run $off --python 3.11 --no-project "$@"; fi
  uv run $off --python 3.11 --no-project "$@"
}
