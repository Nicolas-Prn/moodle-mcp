"""Minimal Moodle Web Service client (REST protocol, stdlib only).

When Moodle refuses the token, the client asks its `renew` callback for another one and repeats the request
once. This is safe for requests that change something too: Moodle checks the token before doing anything.
"""
from __future__ import annotations

import json
import os
import threading
import uuid
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, TypeVar

from . import __version__
from .config import Settings

USER_AGENT = f"moodle-mcp/{__version__}"
REJECTED = ("invalidtoken", "invalidtimedtoken")

T = TypeVar("T")


class MoodleError(RuntimeError):
    pass


class TokenRejectedError(MoodleError):
    """Moodle no longer accepts the token (expired, reset or revoked)."""

    HELP = (
        "Moodle no longer accepts the saved token (expired or reset). Ask the user to run `moodle-mcp renew` in a "
        "terminal on their Mac: it opens the Moodle login page and saves a new token, there and on the computer set "
        "up with `moodle-mcp share`. Without a Mac, `moodle-mcp setup --new-token` replaces the token by hand."
    )


def _flatten(prefix: str, value: Any, out: dict[str, Any]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten(f"{prefix}[{k}]", v, out)
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            _flatten(f"{prefix}[{i}]", v, out)
    elif isinstance(value, bool):
        # Moodle's PARAM_BOOL accepts 1/0; Python's urlencode would send "True"/"False" (invalidparameter).
        out[prefix] = int(value)
    else:
        out[prefix] = value


class Moodle:
    def __init__(self, settings: Settings, renew: Callable[[str, str], str] | None = None):
        """`renew(url, rejected_token)` returns a new token or raises a MoodleError telling what to do."""
        self.url = settings.url
        self._token = settings.token
        self._renew = renew
        self._renew_lock = threading.Lock()

    def _with_token(self, request: Callable[[], T]) -> T:
        used = self._token
        try:
            return request()
        except TokenRejectedError:
            if self._renew is None:
                raise
        with self._renew_lock:  # parallel downloads all fail together: renew once
            if self._token == used:
                self._token = self._renew(self.url, used)
        return request()

    def _scrub(self, text: str) -> str:
        # Error messages end up in the model's context; never let the token leak there.
        return text.replace(self._token, "<token>")

    def call(self, fn: str, **params: Any) -> Any:
        return self._with_token(lambda: self._call(fn, params))

    def _call(self, fn: str, params: dict[str, Any]) -> Any:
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
            if res.get("errorcode") in REJECTED:
                raise TokenRejectedError(TokenRejectedError.HELP)
            raise MoodleError(f"{fn}: {res.get('errorcode')}: {self._scrub(str(res.get('message')))}")
        return res

    def upload(self, path: Path, itemid: int = 0, filename: str | None = None) -> int:
        """Upload a local file to the user's draft area and return the draft item id.

        Pass the id returned by a first upload as `itemid` to put several files in the same draft area.
        Not retried after a timeout: the file may already be stored, and a retry would fail as a duplicate.
        """
        return self._with_token(lambda: self._upload(path, itemid, filename))

    def _upload(self, path: Path, itemid: int, filename: str | None) -> int:
        name = filename or path.name
        boundary = f"----moodle-mcp-{uuid.uuid4().hex}"
        fields = {"token": self._token, "filearea": "draft", "itemid": str(itemid), "filepath": "/"}
        head = b"".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
            for k, v in fields.items()
        )
        quoted = name.replace("\\", "_").replace('"', "%22").replace("\r", "").replace("\n", "")
        head += (f'--{boundary}\r\nContent-Disposition: form-data; name="file_1"; filename="{quoted}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n").encode()
        body = head + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(
            f"{self.url}/webservice/upload.php", body,
            headers={"User-Agent": USER_AGENT, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                res = json.load(r)
        except (OSError, ValueError) as e:
            raise MoodleError(self._scrub(f"uploading {name}: {e}")) from None
        if isinstance(res, dict):  # an exception (e.g. uploads disabled for this token's service)
            if res.get("errorcode") in REJECTED:
                raise TokenRejectedError(TokenRejectedError.HELP)
            raise MoodleError(self._scrub(f"uploading {name}: {res.get('errorcode') or ''} {res.get('error') or res.get('message') or res}".strip()))
        if not res or res[0].get("error") or "itemid" not in res[0]:
            raise MoodleError(self._scrub(f"uploading {name}: {(res[0].get('error') if res else 'empty response')}"))
        return int(res[0]["itemid"])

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
        return self._with_token(lambda: self._download(url, path))

    def _download(self, url: str, path: Path) -> int:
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
                    if any(f'"errorcode":"{code}"'.encode() in first.replace(b" ", b"") for code in REJECTED):
                        raise TokenRejectedError(TokenRejectedError.HELP)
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
