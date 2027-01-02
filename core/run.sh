#!/bin/bash
# Runs a LocalLLM command:  core/run.sh <command> [args]   (see core/cli.py)
. "$(cd "$(dirname "$0")" && pwd -P)/bootstrap.sh"
ll_check_components "${1:-}" >/dev/null || exit 1
INTERACTIVE=1; [ -t 0 ] || INTERACTIVE=0
ll_need_uv $((1 - INTERACTIVE)) || { echo "!! Couldn't install uv (needed to run LocalLLM)."; exit 1; }
LL_EXEC=1 ll_uv_run "$LL_DIR/localllm.py" "$@"
