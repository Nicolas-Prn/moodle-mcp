"""Token renewal, end to end over HTTP against a fake Moodle (tests/fake_moodle.py)."""
import base64
import hashlib
import json
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlparse

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from moodle_mcp import cli, config, renewal, server, sharing
from moodle_mcp.client import Moodle, TokenRejectedError

from fake_moodle import TOKEN, State, serve

OLD = "f" * 32


class Browser:
    """Stands in for the user's browser: answers like Moodle's launch.php does when `logged_in`."""

    def __init__(self):
        self.logged_in = True
        self.token = TOKEN
        self.opened: list[str] = []

    def link(self, page: str) -> str:
        page_url = urlparse(page)
        q = {k: v[0] for k, v in parse_qs(page_url.query).items()}
        assert page_url.path == "/admin/tool/mobile/launch.php" and q["service"] == "moodle_mobile_app"
        signature = hashlib.md5(f"{page_url.scheme}://{page_url.netloc}{q['passport']}".encode()).hexdigest()
        payload = base64.b64encode(f"{signature}:::{self.token}:::private".encode()).decode()
        return f"{q['urlscheme']}://token={payload}"

    def open(self, page: str) -> bool:
        self.opened.append(page)
        if self.logged_in:
            threading.Timer(0.05, renewal.accept_link, [self.link(page)]).start()
        return True


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.delenv("MOODLE_TOKEN", raising=False)
    monkeypatch.delenv("MOODLE_URL", raising=False)
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    renewal.handler_app().mkdir()
    return tmp_path


@pytest.fixture
def browser(monkeypatch):
    b = Browser()
    monkeypatch.setattr(renewal.webbrowser, "open", b.open)
    return b


@pytest.fixture
def moodle(home, monkeypatch):
    state = State()
    httpd = serve(state)
    config.save(config.Settings(state.url, OLD))
    monkeypatch.setattr(server, "_catalog", None)
    monkeypatch.setattr(renewal, "WAIT", 5)
    yield state
    httpd.shutdown()


def client(moodle):
    return Moodle(config.load(), renew=renewal.renew)


def test_expired_token_is_renewed(moodle, browser, home):
    assert "INFO-F403" in server.list_courses()
    assert len(browser.opened) == 1
    assert config.load().token == TOKEN
    assert not (home / "pending.json").exists()
    assert "INFO-F403" in server.list_courses(include_past=True)
    assert len(browser.opened) == 1


def test_login_needed_then_done(moodle, browser, monkeypatch):
    monkeypatch.setattr(renewal, "WAIT", 0.3)
    browser.logged_in = False
    with pytest.raises(ToolError, match="Login needed") as e:
        server.list_courses()
    assert "invalidtoken" not in str(e.value) and OLD not in str(e.value)
    with pytest.raises(ToolError, match="Login needed"):
        server.list_courses()
    assert len(browser.opened) == 1  # the page is not opened again right away

    renewal.accept_link(browser.link(browser.opened[0]))  # the user logs in
    assert "INFO-F403" in server.list_courses()
    assert len(browser.opened) == 1


def test_unanswered_page_is_reopened_less_and_less(home, browser, monkeypatch):
    browser.logged_in = False
    now = [1_000_000.0]
    monkeypatch.setattr(renewal.time, "time", lambda: now[0])
    for minutes, opened in ((0, 1), (4, 1), (2, 2), (6, 2), (5, 3)):
        now[0] += minutes * 60
        with pytest.raises(renewal.LoginNeededError):
            renewal.renew("https://m.example", OLD, wait=0)
        assert len(browser.opened) == opened
    assert len(set(browser.opened)) == 1  # same passport: logging in on an older tab works


def test_token_renewed_by_another_server(moodle, browser):
    m = client(moodle)
    config.save(config.Settings(moodle.url, TOKEN))
    assert m.call("core_webservice_get_site_info")["userid"] == 7
    assert not browser.opened


def test_renewed_token_still_refused(moodle, browser):
    browser.token = "e" * 32
    with pytest.raises(TokenRejectedError, match="moodle-mcp renew"):
        client(moodle).call("core_webservice_get_site_info")
    assert len(browser.opened) == 1


def test_downloads_and_uploads_renew(moodle, browser, tmp_path):
    url = f"{moodle.url}/webservice/pluginfile.php/5/x/report.pdf"
    m, errors = client(moodle), []

    def download(i):
        try:
            m.download(url, tmp_path / f"{i}.pdf")
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=download, args=[i]) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and (tmp_path / "3.pdf").read_bytes() == b"old report"
    assert len(browser.opened) == 1

    m._token = OLD
    assert m.upload(tmp_path / "0.pdf") and len(moodle.uploads) == 1


def test_renew_command(moodle, browser, monkeypatch, capsys):
    monkeypatch.setattr(renewal, "supported", lambda: True)
    monkeypatch.setattr(renewal, "install_handler", lambda command: None)
    for _ in range(2):  # the second time the saved token still works, and Moodle gives the same one
        cli.main(["renew", "--wait", "5"])
        out = capsys.readouterr().out
        assert "Connected to Fake as Student" in out and TOKEN not in out
    assert len(browser.opened) == 2 and config.load().token == TOKEN

    browser.logged_in = False
    with pytest.raises(SystemExit, match="No answer from the login page"):
        cli.main(["renew", "--wait", "0"])


def test_forged_links_are_ignored(home, browser):
    with pytest.raises(ValueError, match="No Moodle login"):
        renewal.accept_link(f"moodle-mcp://token={TOKEN}")
    browser.logged_in = False
    with pytest.raises(renewal.LoginNeededError):
        renewal.renew("https://m.example", OLD, wait=0)
    forged = base64.b64encode(f"{'0' * 32}:::{TOKEN}".encode()).decode()
    for link in (f"moodle-mcp://token={forged}", "moodle-mcp://token=%%%", "moodle-mcp://"):
        with pytest.raises(ValueError) as e:
            renewal.accept_link(link)
        assert TOKEN not in str(e.value)
    assert not config.CONFIG_FILE.exists()


def test_link_file_is_always_removed(home):
    (home / "callback.link").write_text("moodle-mcp://token=abc")
    with pytest.raises(ValueError):
        renewal.accept_link_file()
    assert not (home / "callback.link").exists()


def test_without_link_handler_or_with_env_token(moodle, browser, monkeypatch):
    renewal.handler_app().rmdir()
    with pytest.raises(ToolError, match="moodle-mcp renew"):
        server.list_courses()
    monkeypatch.setenv("MOODLE_TOKEN", OLD)
    with pytest.raises(ToolError, match="MOODLE_TOKEN"):
        server.list_courses()
    assert not browser.opened


def test_new_token_is_shared(home, monkeypatch, capsys):
    monkeypatch.setattr(renewal, "supported", lambda: False)
    config.save(config.Settings("https://m.example", TOKEN))
    received = home / "received"
    script = "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text(sys.stdin.read())"
    cli.main(["share", sys.executable, "-c", script, str(received)])
    assert received.read_text() == TOKEN + "\n" and sharing.up_to_date()
    assert TOKEN not in capsys.readouterr().out + (home / "share.json").read_text()

    received.unlink()
    assert sharing.send() is None and not received.exists()  # already sent
    config.save(config.Settings("https://m.example", OLD))
    (home / "callback.link").write_text("x")
    monkeypatch.setattr(renewal, "accept_link", lambda link: None)
    cli.main(["accept-link"])
    assert received.read_text() == OLD + "\n"


def test_unreachable_computer_is_retried(home):
    config.save(config.Settings("https://m.example", TOKEN))
    sharing.configure([sys.executable, "-c", "import sys; sys.exit('refused ' + sys.stdin.read())"])
    assert sharing.send() == "refused <token>" and not sharing.up_to_date()
    sharing.configure(["/does/not/exist"])
    assert sharing.send() == "FileNotFoundError"
    sharing.stop()
    assert sharing.up_to_date()


@pytest.mark.skipif(sys.platform != "darwin", reason="the link handler is a macOS app")
def test_link_handler_builds(home, monkeypatch):
    monkeypatch.setattr(renewal, "LSREGISTER", "/usr/bin/true")
    app = renewal.install_handler(["/path with 'quote'/moodle-mcp"])
    subprocess.run(["codesign", "--verify", str(app)], check=True)
    info = json.loads(subprocess.run(["plutil", "-convert", "json", "-o", "-", str(app / "Contents/Info.plist")],
                                     check=True, capture_output=True).stdout)
    assert info["CFBundleURLTypes"][0]["CFBundleURLSchemes"] == ["moodle-mcp"]
