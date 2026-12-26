"""Command line: `moodle-mcp setup | renew | share | install | uninstall | status | serve`."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

from . import __version__, config, renewal, sharing
from .client import Moodle, MoodleError

NAME = "moodle"
REPO = "git+https://github.com/Nicolas-Prn/moodle-mcp"


# ---------------------------------------------------------------- server command registered in clients

def server_command() -> list[str]:
    """Absolute command AI clients should launch (desktop apps do not inherit the shell's PATH)."""
    exe = shutil.which("moodle-mcp") or sys.argv[0]
    exe = str(Path(exe).resolve()) if exe and Path(exe).exists() else exe
    ephemeral = exe and re.search(r"[/\\](\.cache|Caches|cache)[/\\]uv[/\\]", exe)
    if not exe or ephemeral:
        uvx = shutil.which("uvx")
        if uvx:
            return [uvx, "--from", REPO, "moodle-mcp", "serve"]
    return [exe, "serve"]


# ---------------------------------------------------------------- AI clients

def _desktop_config() -> Path:
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    if system == "Windows":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Claude/claude_desktop_config.json"
    return Path.home() / ".config/Claude/claude_desktop_config.json"


def _json_merge(path: Path, cmd: list[str] | None) -> str:
    """Add (cmd) or remove (None) our entry in a `{"mcpServers": {...}}` JSON config file."""
    data = json.loads(path.read_text() or "{}") if path.exists() else {}
    servers = data.setdefault("mcpServers", {})
    if cmd is None:
        if servers.pop(NAME, None) is None:
            return "not registered"
    else:
        servers[NAME] = {"command": cmd[0], "args": cmd[1:]}
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")
    return f"updated {path}"


def _codex(cmd: list[str] | None) -> str:
    path = Path.home() / ".codex/config.toml"
    text = path.read_text() if path.exists() else ""
    # Drop our previous table (up to the next table header), then append the new one.
    text = re.sub(rf"(?ms)^\[mcp_servers\.{NAME}\]\n.*?(?=^\[|\Z)", "", text).rstrip()
    if cmd is not None:
        args = ", ".join(json.dumps(a) for a in cmd[1:])
        text += f'\n\n[mcp_servers.{NAME}]\ncommand = {json.dumps(cmd[0])}\nargs = [{args}]\n'
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.lstrip() + ("\n" if text and not text.endswith("\n") else ""))
    return f"updated {path}"


def _claude_code(cmd: list[str] | None) -> str:
    claude = shutil.which("claude")
    subprocess.run([claude, "mcp", "remove", "--scope", "user", NAME], capture_output=True)
    if cmd is None:
        return "removed (user scope)"
    res = subprocess.run([claude, "mcp", "add", "--scope", "user", NAME, "--", *cmd], capture_output=True, text=True)
    if res.returncode:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip())
    return "registered for all projects (user scope)"


CLIENTS = {
    "claude-code": ("Claude Code", lambda: shutil.which("claude"), _claude_code),
    "claude-desktop": ("Claude Desktop", lambda: _desktop_config().parent.exists(),
                       lambda cmd: _json_merge(_desktop_config(), cmd)),
    "codex": ("Codex", lambda: (Path.home() / ".codex").exists() or shutil.which("codex"), _codex),
    "cursor": ("Cursor", lambda: (Path.home() / ".cursor").exists(),
               lambda cmd: _json_merge(Path.home() / ".cursor/mcp.json", cmd)),
    "gemini": ("Gemini CLI", lambda: (Path.home() / ".gemini").exists(),
               lambda cmd: _json_merge(Path.home() / ".gemini/settings.json", cmd)),
    "windsurf": ("Windsurf", lambda: (Path.home() / ".codeium/windsurf").exists(),
                 lambda cmd: _json_merge(Path.home() / ".codeium/windsurf/mcp_config.json", cmd)),
}


def _ask(question: str, default: bool = True) -> bool:
    answer = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not answer else answer.startswith("y")


def install(names: list[str] | None, yes: bool, remove: bool = False) -> None:
    cmd = None if remove else server_command()
    chosen = names or [k for k, (_, detect, _) in CLIENTS.items() if detect()]
    if not chosen:
        print("No supported AI client detected.")
    for key in chosen:
        if key not in CLIENTS:
            print(f"  ? unknown client {key!r} (known: {', '.join(CLIENTS)})")
            continue
        label, _, apply = CLIENTS[key]
        if not yes and not _ask(f"{'Remove from' if remove else 'Add to'} {label}?"):
            continue
        try:
            print(f"  ✓ {label}: {apply(cmd)}")
        except Exception as e:
            print(f"  ✗ {label}: {e}")
    if cmd:
        print("\nRestart Claude Desktop / Cursor / other open apps to load the server.")
        print("Any other MCP client: add a stdio server with this command:")
        print("  " + " ".join(f'"{a}"' if " " in a else a for a in cmd))


# ---------------------------------------------------------------- token

def token_instructions(url: str) -> str:
    launch = f"{url}/admin/tool/mobile/launch.php?service=moodle_mobile_app&passport=1&urlscheme=moodlemobile"
    return f"""\
Get your Moodle token (it gives access to your Moodle account; keep it private):

  Option A — Security keys page (easiest, if your Moodle shows it)
    1. Log in to {url} in your browser.
    2. Open {url}/user/managetoken.php
       (Profile picture → Preferences → Security keys).
    3. Copy the key of the "Moodle mobile web service" row.

  Option B — if there is no such page or row
    1. Log in to {url} in Chrome, Edge or Firefox.
    2. Open the developer tools (F12 or Cmd+Option+I) → "Network" tab.
    3. In the same tab, open:
       {launch}
    4. Click the request named launch.php (red/failed is normal), then in its Response Headers
       copy the whole "location" value: moodlemobile://token=...
"""


def _install_link_handler() -> None:
    renewal.install_handler(server_command()[:-1])


def renew(wait: float) -> None:
    if not renewal.supported():
        sys.exit("✗ Automatic renewal only works on macOS for now. Run `moodle-mcp setup --new-token` instead.")
    _install_link_handler()
    url = config.site_url()
    print(f"Opening {url} in your browser. Log in there if it asks you to, and allow it to open "
          "\"Moodle MCP Login\".")
    try:
        token = renewal.renew(url, None, wait=wait, force=True)
    except renewal.LoginNeededError:
        sys.exit("✗ No answer from the login page yet. You can still log in there: the token will be saved then.")
    site = Moodle(config.Settings(url, token)).call("core_webservice_get_site_info")
    print(f"✓ Connected to {site['sitename']} as {site['fullname']}.")


def share(command: list[str], stop: bool) -> None:
    if stop:
        sharing.stop()
        print("✓ New tokens stay on this computer.")
        return
    if command:
        sharing.configure(command)
    elif not sharing.load():
        sys.exit("Nothing is shared. Give the command that receives the token on its standard input (see the README).")
    print("Sharing with: " + shlex.join(sharing.load()["command"]))
    if problem := sharing.send():
        sys.exit(f"✗ The token could not be sent: {problem}")
    print("✓ The other computer has the current token.")


def setup(args) -> None:
    print(f"moodle-mcp {__version__} setup\n")
    try:
        current = config.load()
    except config.NotConfiguredError:
        current = None
    url = args.url or input(f"Moodle address [{current.url if current else config.DEFAULT_URL}]: ").strip()
    url = config.normalize_url(url or (current.url if current else config.DEFAULT_URL))

    token = None
    if args.token_stdin:
        token = config.parse_token(sys.stdin.readline())
    elif current and current.url == url and not args.new_token and _ask("A token is already saved. Keep it?"):
        token = current.token
    while token is None:
        print("\n" + token_instructions(url))
        if _ask("Open the Security keys page in your browser now?"):
            webbrowser.open(f"{url}/user/managetoken.php")
        pasted = getpass.getpass("Paste the token or the moodlemobile://token=... URL (hidden): ")
        try:
            token = config.parse_token(pasted)
        except ValueError as e:
            print(f"  ✗ {e}. Try again.")

    try:
        site = Moodle(config.Settings(url, token)).call("core_webservice_get_site_info")
    except MoodleError as e:
        sys.exit(f"✗ The token does not work: {e}")
    config.save(config.Settings(url, token))
    print(f"✓ Connected to {site['sitename']} as {site['fullname']}. Token saved in {config.CONFIG_FILE}")

    if renewal.supported():
        try:
            _install_link_handler()
            print("✓ Automatic renewal is on: when Moodle resets the token, your browser is used to get a new one.")
        except (OSError, subprocess.CalledProcessError) as e:
            print(f"  ✗ Automatic renewal could not be set up: {e}")

    if args.no_install:
        return
    print("\nRegister the server in your AI apps:")
    install(None, args.yes)
    print("\nDone. Try asking your assistant: \"What are my upcoming Moodle deadlines?\"")


def status() -> None:
    print(f"moodle-mcp {__version__}\nconfig: {config.CONFIG_FILE}")
    try:
        s = config.load()
        site = Moodle(s).call("core_webservice_get_site_info")
        print(f"✓ {s.url}: logged in as {site['fullname']}")
    except (config.NotConfiguredError, MoodleError) as e:
        print(f"✗ {e}")
    if renewal.supported():
        on = renewal.handler_app().exists()
        print("automatic renewal: " + ("on" if on else "off (run `moodle-mcp renew` to turn it on)"))
    if sharing.load():
        print("shared with the other computer: " + ("yes" if sharing.up_to_date() else "not yet (run `moodle-mcp share`)"))
    print("server command: " + " ".join(server_command()))
    for key, (label, detect, _) in CLIENTS.items():
        print(f"  {label:15} {'detected' if detect() else '-'}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="moodle-mcp", description="MCP server for Moodle.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="run the MCP server on stdio (what AI clients launch)")
    s = sub.add_parser("setup", help="save your Moodle token and register the server in your AI apps")
    s.add_argument("--url", help=f"Moodle address (default {config.DEFAULT_URL})")
    s.add_argument("--token-stdin", action="store_true", help="read the token from stdin instead of prompting")
    s.add_argument("--new-token", action="store_true", help="replace the saved token")
    s.add_argument("--no-install", action="store_true", help="only save the token")
    s.add_argument("-y", "--yes", action="store_true", help="register in every detected app without asking")
    for name, help_ in (("install", "register the server in AI apps"), ("uninstall", "unregister it")):
        i = sub.add_parser(name, help=help_)
        i.add_argument("clients", nargs="*", help=f"any of: {', '.join(CLIENTS)} (default: all detected)")
        i.add_argument("-y", "--yes", action="store_true")
    r = sub.add_parser("renew", help="get a new token through your browser, and turn on automatic renewal (macOS)")
    r.add_argument("--wait", type=float, default=300, help="seconds to wait for the login (default 300)")
    sh = sub.add_parser("share", help="send each new token to another computer of yours")
    sh.add_argument("--stop", action="store_true", help="stop sharing")
    sh.add_argument("command", nargs=argparse.REMAINDER, help="command that receives the token on standard input")
    sub.add_parser("accept-link")  # run by the link handler app
    sub.add_parser("status", help="check the token and show detected apps")
    args = p.parse_args(argv)

    if args.cmd == "serve" or (args.cmd is None and not sys.stdin.isatty()):
        from .server import serve
        serve()
    elif args.cmd == "setup":
        try:
            setup(args)
        except (KeyboardInterrupt, EOFError):
            sys.exit("\nCancelled.")
        except ValueError as e:
            sys.exit(f"✗ {e}")
    elif args.cmd in ("install", "uninstall"):
        install(args.clients, args.yes, remove=args.cmd == "uninstall")
        if args.cmd == "uninstall" and not args.clients:
            renewal.uninstall_handler()
    elif args.cmd == "renew":
        try:
            renew(args.wait)
        except KeyboardInterrupt:
            sys.exit("\nCancelled.")
        except MoodleError as e:
            sys.exit(f"✗ {e}")
        except subprocess.CalledProcessError as e:
            sys.exit(f"✗ The link handler could not be built: {e}")
    elif args.cmd == "share":
        share(args.command, args.stop)
    elif args.cmd == "accept-link":
        try:
            renewal.accept_link_file()
        except ValueError as e:
            sys.exit(str(e))
        sharing.send()
    elif args.cmd == "status":
        status()
    else:
        p.print_help()
