# Helping someone set up LocalLLM (Bunkr)

This folder is an offline AI chat, coding agent and library for a Mac (Apple Silicon) or an Ubuntu PC. It can also
be booted from a USB drive. You are probably here because someone is setting it up while they still have internet.

## Start here
1. Run `bash status.sh`. Ask what they want to do before changing anything.
2. Read `README.md` for the task at hand. On a boot drive, also read `bootcard/README.md`.

## Useful commands
| Task | Command |
|---|---|
| Control panel | `bash panel.sh` (http://127.0.0.1:8899) |
| Full setup, needs internet | `bash install.sh` (`--no-library` skips the ~350 GB library) |
| Start / stop | `bash start.sh` / `bash stop.sh` |
| All commands | `bash core/run.sh --help` |
| Logs | `logs/`, or `$LOCALLLM_STATE/logs` when that is set |
| Graphics card | `nvidia-smi`, `ubuntu-drivers devices` |
| Network | `nmcli device wifi list`, `nmcli device status` |

On a boot drive, this folder is on a shared exFAT area (no Linux permissions or links). Settings, logs and the
workspace are in `~/.localllm` (`LOCALLLM_STATE`), and the `localllm` user can use `sudo` without a password.

## Rules
- Ask before using `sudo`, installing system packages, or changing drivers or boot settings.
- Never format, partition or write to a disk yourself. `erase-drive` and `make-card` erase whole drives: the person
  runs those and types the confirmation. Leave the PC's own disks alone.
- Don't weaken the sandbox, open ports beyond 127.0.0.1, or turn off a failing check. Find out why it fails.
- Everything must keep working with no internet. Don't add a step to normal startup that needs it.
- Don't read chat history (`webui-data/`) or keys unless asked.

## Changing the code
Python in `core/` uses only the standard library. Run `python3 -m unittest discover -s tests` and keep changes small.
