"""Token renewal through Moodle's own mobile-app login page.

Moodle's `admin/tool/mobile/launch.php` gives a token to whoever is logged in to Moodle in the browser, by
redirecting to `<scheme>://token=<payload>`. When Moodle refuses the saved token:

1. `renew()` opens that page in the user's browser with a one-time random "passport" (`pending.json`);
2. if the browser session is still valid Moodle redirects at once, otherwise the user logs in as usual first;
3. macOS hands the `moodle-mcp://` link to a small link handler app (built by `install_handler()`), which writes
   it to `callback.link` and runs `moodle-mcp accept-link`;
4. `accept_link()` checks that the link answers our passport, saves the token and removes `pending.json`, which
   is what `renew()` waits for.

No password is ever seen here: the login happens on the university's page. The token never appears in a
command line, a message or a log. Several servers run at once (one per AI app or session), so they share
`pending.json`: only one of them opens the page and all of them pick up the new token.
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import os
import platform
import plistlib
import secrets
import shlex
import shutil
import subprocess
import time
import urllib.parse
import webbrowser
from pathlib import Path

from . import config
from .client import MoodleError, TokenRejectedError

SCHEME = "moodle-mcp"
BUNDLE_ID = "io.github.nicolas-prn.moodle-mcp.link-handler"
LSREGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework"
              "/Support/lsregister")

WAIT = 45  # seconds a request waits for the browser; AI apps give up on a tool after a minute or so
REOPEN_AFTER = 5 * 60  # doubled each time the page is left unanswered, so background use does not pile up tabs
REOPEN_MAX = 6 * 3600


class LoginNeededError(MoodleError):
    pass


def _pending_file() -> Path:
    return config.HOME / "pending.json"


def _link_file() -> Path:
    return config.HOME / "callback.link"


def handler_app() -> Path:
    return config.HOME / "Moodle MCP Login.app"


def _pending() -> dict | None:
    try:
        return json.loads(_pending_file().read_text())
    except (FileNotFoundError, ValueError):
        return None


@contextlib.contextmanager
def _exclusive():
    """Serialize the "is the page already open?" check between server processes."""
    import fcntl  # not available on Windows, where the link handler is not supported either

    config.HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(config.HOME / "renewal.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def launch_url(url: str, passport: str) -> str:
    query = urllib.parse.urlencode({"service": "moodle_mobile_app", "passport": passport, "urlscheme": SCHEME})
    return f"{url}/admin/tool/mobile/launch.php?{query}"


def _open_page(url: str, force: bool) -> float:
    """Open the login page unless it was opened recently; return when it was last opened."""
    with _exclusive():
        now = time.time()
        pending = _pending()
        if pending is None or pending["url"] != url:
            pending = {"url": url, "passport": secrets.token_urlsafe(24), "opened": 0, "times": 0}
        pause = min(REOPEN_AFTER * 2 ** max(pending["times"] - 1, 0), REOPEN_MAX)
        if force or now - pending["opened"] >= pause:
            # The passport is kept until it is used, so logging in on an older tab still works.
            pending.update(opened=now, times=pending["times"] + 1)
            config.write_private(_pending_file(), json.dumps(pending))
            webbrowser.open(launch_url(url, pending["passport"]))
        return pending["opened"]


def renew(url: str, rejected: str | None, wait: float | None = None, force: bool = False) -> str:
    """Return a token that replaces `rejected`, going through the browser if no other server did it already.

    `force` always opens the page, even if another token is saved or the page was opened recently.
    """
    if os.environ.get("MOODLE_TOKEN"):
        raise TokenRejectedError(
            "Moodle refused the token set in the MOODLE_TOKEN environment variable (expired or reset). "
            "Replace it there, or remove it and run `moodle-mcp renew`."
        )
    saved = config.saved_token(url)
    if saved and saved != rejected and not force:
        return saved
    if not handler_app().exists():
        raise TokenRejectedError(TokenRejectedError.HELP)

    opened = _open_page(url, force)
    deadline = opened + (WAIT if wait is None else wait)
    while _pending() is not None:
        if time.time() >= deadline:
            raise LoginNeededError(
                f"Login needed: Moodle ({url}) no longer accepts the saved token. The login page is open in the "
                "user's browser. Ask the user to log in there as usual, then to repeat the request: the connection "
                "will be renewed by itself, nothing has to be copied. If the page was closed, "
                "`moodle-mcp renew` in a terminal opens it again."
            )
        time.sleep(0.2)
    token = config.saved_token(url)
    if not token or token == rejected:
        raise TokenRejectedError(TokenRejectedError.HELP)
    return token


def accept_link(link: str) -> None:
    """Save the token carried by a `moodle-mcp://token=...` link, if it answers the page we opened."""
    pending = _pending()
    if pending is None:
        raise ValueError("No Moodle login was in progress, so this link was ignored.")
    payload = link.strip().partition("token=")[2].rstrip("/")
    try:
        signature = base64.b64decode(payload + "=" * (-len(payload) % 4)).decode().split(":::")[0]
    except (binascii.Error, UnicodeDecodeError):
        raise ValueError("Moodle sent an unreadable answer.") from None
    # Any website can open a moodle-mcp:// link; only Moodle knows the passport of this login.
    expected = hashlib.md5((pending["url"] + pending["passport"]).encode()).hexdigest()
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        raise ValueError("This link does not match the Moodle login in progress, so it was ignored.")
    config.save(config.Settings(pending["url"], config.parse_token(link)))
    _pending_file().unlink(missing_ok=True)


def accept_link_file() -> None:
    try:
        link = _link_file().read_text()
    except FileNotFoundError:
        raise ValueError("No Moodle login link was received.") from None
    finally:
        _link_file().unlink(missing_ok=True)
    accept_link(link)


# ---------------------------------------------------------------- link handler app (macOS)

def _applescript_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def handler_script(command: list[str]) -> str:
    accept = f"MOODLE_MCP_HOME={shlex.quote(str(config.HOME))} {shlex.join([*command, 'accept-link'])}"
    # The link goes through a file in our private folder because command lines are visible to other processes.
    return f"""\
on open location theLink
	try
		set linkFile to open for access (POSIX file {_applescript_string(str(_link_file()))}) with write permission
		set eof linkFile to 0
		write theLink to linkFile
		close access linkFile
		do shell script {_applescript_string(accept)}
	on error problem
		display alert "Moodle login" message problem
	end try
end open location
"""


def supported() -> bool:
    return platform.system() == "Darwin"


def install_handler(command: list[str]) -> Path:
    """Build the app that receives `moodle-mcp://` links and register it with macOS.

    `command` runs moodle-mcp; the app adds the `accept-link` argument.
    """
    app = handler_app()
    config.HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.rmtree(app, ignore_errors=True)
    subprocess.run(["osacompile", "-o", str(app), "-"], input=handler_script(command), text=True, check=True,
                   capture_output=True)
    plist = app / "Contents/Info.plist"
    info = plistlib.loads(plist.read_bytes())
    info.update(
        CFBundleIdentifier=BUNDLE_ID,
        CFBundleName="Moodle MCP Login",
        CFBundleURLTypes=[{"CFBundleURLName": "Moodle login", "CFBundleURLSchemes": [SCHEME]}],
        LSUIElement=True,
    )
    plist.write_bytes(plistlib.dumps(info))
    # Editing Info.plist breaks the signature osacompile made, and macOS refuses to start a broken one.
    subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True, capture_output=True)
    subprocess.run([LSREGISTER, "-f", str(app)], check=True, capture_output=True)
    return app


def uninstall_handler() -> None:
    app = handler_app()
    if app.exists():
        subprocess.run([LSREGISTER, "-u", str(app)], capture_output=True)
        shutil.rmtree(app, ignore_errors=True)
