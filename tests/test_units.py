import base64
import json

import pytest

from moodle_mcp import cli, config, downloads, updates
from moodle_mcp.text import html_to_text, parse_pages

TOKEN = "0123456789abcdef0123456789abcdef"


def test_parse_token_raw_and_mobile_url():
    assert config.parse_token(f"  {TOKEN.upper()}\n") == TOKEN
    payload = base64.b64encode(f"signature:::{TOKEN}:::private".encode()).decode().rstrip("=")
    assert config.parse_token(f"moodlemobile://token={payload}") == TOKEN
    assert config.parse_token(f"Location: moodlemobile://token={payload}") == TOKEN
    with pytest.raises(ValueError):
        config.parse_token("not a token")


def test_save_as_paths_cannot_escape():
    assert str(downloads.relative("Labs/Lab 1.pdf")) == "Labs/Lab 1.pdf"
    for bad in ("../x.pdf", "/etc/x", "~/x", "a/../../x", "C:\\x", ""):
        with pytest.raises(ValueError):
            downloads.relative(bad)
    with pytest.raises(ValueError):
        downloads.dest_root("relative/dir")


def test_parse_pages():
    assert parse_pages(None, 3) == [0, 1, 2]
    assert parse_pages("2", 5) == [1]
    assert parse_pages("1,3-4", 5) == [0, 2, 3]
    assert parse_pages("4-", 5) == [3, 4]
    assert parse_pages("9", 5) == []


def test_html_to_text_tables_and_links():
    markup = "<table><tr>\n<td>Day</td>\n<td>Date</td></tr><tr><td></td></tr></table><p>see <a href='u'>this</a></p>"
    assert html_to_text(markup) == "Day | Date\n\nsee [this](u)"


def test_diff():
    before = {"a": {"what": "A", "sig": [1]}, "b": {"what": "B", "sig": [1]}}
    after = {"a": {"what": "A", "sig": [2], "ref": "1/a.pdf"}, "c": {"what": "C", "sig": [1]}}
    assert updates.diff(before, after) == ["+ new      C", "~ changed  A  [`1/a.pdf`]", "- removed  B"]


def test_client_config_files(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)
    cmd = ["/bin/moodle-mcp", "serve"]

    path = tmp_path / ".cursor/mcp.json"
    path.parent.mkdir()
    path.write_text('{"mcpServers": {"other": {"command": "x"}}}')
    cli._json_merge(path, cmd)
    data = json.loads(path.read_text())
    assert data["mcpServers"]["moodle"] == {"command": "/bin/moodle-mcp", "args": ["serve"]}
    assert "other" in data["mcpServers"]
    cli._json_merge(path, None)
    assert "moodle" not in json.loads(path.read_text())["mcpServers"]

    toml = tmp_path / ".codex/config.toml"
    toml.parent.mkdir()
    toml.write_text('model = "x"\n\n[mcp_servers.moodle]\ncommand = "old"\nargs = []\n\n[other]\nk = 1\n')
    cli._codex(cmd)
    text = toml.read_text()
    assert text.count("[mcp_servers.moodle]") == 1 and '"old"' not in text and "[other]" in text
    assert 'command = "/bin/moodle-mcp"\nargs = ["serve"]' in text
