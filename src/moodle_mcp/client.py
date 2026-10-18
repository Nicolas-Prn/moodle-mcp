"""Minimal Moodle Web Service client (REST protocol, stdlib only)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__
from .config import Settings

USER_AGENT = f"moodle-mcp/{__version__}"


class MoodleError(RuntimeError):
    pass


def _flatten(prefix: str, value: Any, out: dict[str, Any]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten(f"{prefix}[{k}]", v, out)
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            _flatten(f"{prefix}[{i}]", v, out)
    else:
        out[prefix] = value


class Moodle:
    def __init__(self, settings: Settings):
        self.url = settings.url
        self._token = settings.token

    def _scrub(self, text: str) -> str:
        # Error messages end up in the model's context; never let the token leak there.
        return text.replace(self._token, "<token>")

    def call(self, fn: str, **params: Any) -> Any:
        data: dict[str, Any] = {"wstoken": self._token, "wsfunction": fn, "moodlewsrestformat": "json"}
        for k, v in params.items():
            if v is not None:
                _flatten(k, v, data)
        body = urllib.parse.urlencode(data).encode()
        req = urllib.request.Request(
            f"{self.url}/webservice/rest/server.php", body, headers={"User-Agent": USER_AGENT}
        )
        # Some Moodle servers (uv.ulb.ac.be) occasionally leave a request hanging; retrying is faster.
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    res = json.load(r)
                break
            except (TimeoutError, OSError) as e:
                if attempt == 3:
                    raise MoodleError(self._scrub(f"{fn}: cannot reach {self.url} ({e})")) from None
        if isinstance(res, dict) and "exception" in res:
            raise MoodleError(f"{fn}: {res.get('errorcode')}: {self._scrub(str(res.get('message')))}")
        return res

    def owns(self, url: str) -> bool:
        return url.startswith(self.url + "/")

    def _authenticated(self, url: str) -> str:
        if not self.owns(url):
            raise MoodleError(f"refusing to send the token to a non-Moodle URL: {url}")
        if "/webservice/pluginfile.php/" not in url:
            url = url.replace("/pluginfile.php/", "/webservice/pluginfile.php/", 1)
        url = url.replace("/tokenpluginfile.php/", "/webservice/pluginfile.php/", 1)
        sep = "&" if "?" in url else "?"
        return f"{url}{sep}token={self._token}"

    def download(self, url: str, path: Path) -> int:
        """Download a Moodle file to `path` (atomically) and return its size. Never overwrites."""
        if path.exists():
            raise FileExistsError(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.part")
        req = urllib.request.Request(self._authenticated(url), headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=300) as r, open(tmp, "wb") as f:
                first = r.read(1 << 20)
                # Moodle reports access errors as a 200 JSON body instead of the file.
                if "json" in r.headers.get("Content-Type", "") and b'"errorcode"' in first[:500]:
                    raise MoodleError(self._scrub(f"{url}: {first[:300].decode(errors='replace')}"))
                chunk = first
                while chunk:
                    f.write(chunk)
                    chunk = r.read(1 << 20)
            if path.exists():
                raise FileExistsError(path)
            os.replace(tmp, path)
            return path.stat().st_size
        except urllib.error.URLError as e:
            raise MoodleError(self._scrub(f"{url}: {e}")) from None
        finally:
            tmp.unlink(missing_ok=True)
