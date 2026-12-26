"""Settings storage: Moodle URL + token, shared by every AI client on the machine.

Everything lives in `~/.config/moodle-mcp/` (override with `MOODLE_MCP_HOME`):
`config.json` (URL + token, mode 600), `state.json` (snapshot used by `check_updates`),
`cache/` (files fetched by `read_file`) and the files used to renew the token (see `renewal.py`).

`MOODLE_URL` / `MOODLE_TOKEN` environment variables take precedence over `config.json`, for clients
or setups where passing the token through the MCP config is preferred.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_URL = "https://uv.ulb.ac.be"

HOME = Path(os.environ.get("MOODLE_MCP_HOME") or Path.home() / ".config" / "moodle-mcp")
CONFIG_FILE = HOME / "config.json"
STATE_FILE = HOME / "state.json"
CACHE_DIR = HOME / "cache"


class NotConfiguredError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    url: str
    token: str


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not re.match(r"^https?://", url):
        url = "https://" + url
    return url


def _stored() -> dict:
    return json.loads(CONFIG_FILE.read_text()) if CONFIG_FILE.exists() else {}


def site_url() -> str:
    return normalize_url(os.environ.get("MOODLE_URL") or _stored().get("url") or DEFAULT_URL)


def saved_token(url: str) -> str | None:
    """The token currently in `config.json`, if it belongs to this Moodle."""
    stored = _stored()
    return stored.get("token") if normalize_url(stored.get("url") or DEFAULT_URL) == url else None


def load() -> Settings:
    stored = _stored()
    token = os.environ.get("MOODLE_TOKEN") or stored.get("token")
    if not token:
        raise NotConfiguredError(
            "No Moodle token configured. Run `moodle-mcp setup` in a terminal (see the README)."
        )
    return Settings(site_url(), token)


def write_private(path: Path, text: str) -> None:
    """Write a file atomically, readable by the user only."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def save(settings: Settings) -> None:
    write_private(CONFIG_FILE, json.dumps({"url": settings.url, "token": settings.token}, indent=1))


def parse_token(text: str) -> str:
    """Extract a web service token from what the user pasted.

    Accepts the raw 32-character token, or the `moodlemobile://token=<base64>` redirect URL (optionally
    with a leading `Location:` header name), whose payload is `<signature>:::<token>[:::<private token>]`.
    """
    text = text.strip().strip("'\"")
    if "token=" in text:
        payload = text.split("token=", 1)[1].strip().strip("/")
        payload += "=" * (-len(payload) % 4)
        try:
            parts = base64.b64decode(payload).decode().split(":::")
        except (binascii.Error, UnicodeDecodeError) as e:
            raise ValueError("could not decode the moodlemobile:// URL") from e
        if len(parts) < 2:
            raise ValueError("unexpected moodlemobile:// payload")
        text = parts[1]
    if not re.fullmatch(r"[0-9a-fA-F]{32}", text):
        raise ValueError("a Moodle token is 32 hexadecimal characters")
    return text.lower()
