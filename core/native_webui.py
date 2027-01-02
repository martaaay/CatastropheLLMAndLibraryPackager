"""Isolated Python entry point for native Linux chat."""
import argparse
from importlib import metadata
import os
from pathlib import Path
import secrets
import sys

VERSION = "0.14.3"


def native_linux(platform, compose):
    return platform.startswith("linux") and not compose


def interpreter(uvx, online):
    options = [] if online else ["--offline"]
    return [uvx, *options, "--python", "3.11", "--from", f"open-webui=={VERSION}", "python", "-I"]


def supported(version, platform, compose):
    return native_linux(platform, compose) and version == VERSION


def chat_only(app):
    """Do not forward terminal management to stock handlers without the sandbox hook."""
    async def restricted(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            parts = scope["path"].lower().split("/")
            if any(part in {"machine", "machines", "terminal", "terminals"} for part in parts):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await send({"type": "http.response.start", "status": 503})
                    await send({"type": "http.response.body", "body": b""})
                return
        await app(scope, receive, send)

    return restricted


def configure(app):
    try:
        version = metadata.version("open-webui")
        if supported(version, sys.platform, os.environ.get("LOCALLLM_COMPOSE") == "1"):
            # Never put core/ on sys.path: its platform package shadows the stdlib.
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            try:
                from core import managed_terminal
            finally:
                sys.path.pop(0)
            managed_terminal.install(app)
            return app
    except Exception:
        # Import and provisioning errors can contain private configuration.
        print("AI terminal initialization failed.", file=sys.stderr)
    print("AI terminal unavailable; serving chat only.", file=sys.stderr)
    return chat_only(app)


def main():
    parser = argparse.ArgumentParser()
    # The stop command matches open-webui in the worker argv, not just the uvx parent.
    parser.add_argument("--open-webui-port", dest="port", type=int, required=True)
    args = parser.parse_args()

    import uvicorn

    os.environ["FROM_INIT_PY"] = "true"
    from open_webui import env

    # Set all keys before WebUI imports their values. Never persist session keys.
    env.WEBUI_SECRET_KEY = secrets.token_urlsafe(48)
    env.OAUTH_SESSION_TOKEN_ENCRYPTION_KEY = env.WEBUI_SECRET_KEY
    env.OAUTH_CLIENT_INFO_ENCRYPTION_KEY = env.WEBUI_SECRET_KEY
    from open_webui.main import app

    uvicorn.run(configure(app), host="127.0.0.1", port=args.port, workers=1)


if __name__ == "__main__":
    main()
