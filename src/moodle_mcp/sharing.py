"""Send each new token to another computer of the user that cannot open a browser (e.g. a home server).

`moodle-mcp share <command...>` saves a command, typically `ssh server moodle-mcp setup --token-stdin ...`. It is
run with the token on its standard input, never as an argument, after each renewal. If the other computer cannot be
reached, the next server that starts here tries again: `share.json` keeps a hash of the last token that was sent.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from pathlib import Path

from . import config

TIMEOUT = 60


def _file() -> Path:
    return config.HOME / "share.json"


def load() -> dict | None:
    try:
        return json.loads(_file().read_text())
    except (FileNotFoundError, ValueError):
        return None


def configure(command: list[str]) -> None:
    config.write_private(_file(), json.dumps({"command": command, "sent": None}, indent=1))


def stop() -> None:
    _file().unlink(missing_ok=True)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def up_to_date() -> bool:
    share, token = load(), config.saved_token(config.site_url())
    return not share or not token or share.get("sent") == _hash(token)


def send() -> str | None:
    """Send the saved token if the other computer does not have it yet. Return what went wrong, if anything."""
    if up_to_date():
        return None
    share, token = load(), config.saved_token(config.site_url())
    try:
        res = subprocess.run(share["command"], input=token + "\n", capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return type(e).__name__
    if res.returncode:
        return (res.stderr or res.stdout).strip().replace(token, "<token>")[-500:] or f"exit code {res.returncode}"
    config.write_private(_file(), json.dumps({**share, "sent": _hash(token)}, indent=1))
    return None


def send_in_background() -> None:
    if not up_to_date():
        threading.Thread(target=send, daemon=True).start()
