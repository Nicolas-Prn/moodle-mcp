# moodle-mcp

Let your AI assistant work with your Moodle courses. Ask things like:

> *What do I have to hand in this week?*
> *Anything new on Moodle since last time?*
> *Summarize the latest slides of INFO-F403.*
> *Download the new exercise sheets of the crypto course into my OneDrive course folder.*
> *Enrol me in INFO-F308.*
> *Hand in ~/Projects/compiler/report.pdf for the F403 project.*

`moodle-mcp` is an [MCP](https://modelcontextprotocol.io) server: a small program that AI apps (Claude Code,
Claude Desktop, Codex, Cursor, Gemini CLI, Windsurf…) launch in the background to get extra tools. It talks to
Moodle with **your own** token, through the same API as the official Moodle mobile app. It only changes your
Moodle account when you ask it to enrol you in a course or hand in an assignment.

Made for the ULB (`uv.ulb.ac.be`, the default), but it works with any Moodle site that allows the mobile app.

## Install (5 minutes)

**1. Install [uv](https://docs.astral.sh/uv/)** (a Python tool installer). Skip this step if you already have it.

- macOS / Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
- Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`

Then open a **new** terminal.

**2. Install moodle-mcp**

```sh
uv tool install git+https://github.com/Nicolas-Prn/moodle-mcp
```

**3. Run the setup**

```sh
moodle-mcp setup
```

It asks for your Moodle token (see below), checks it, then offers to register the server in every AI app it
finds on your computer. Restart Claude Desktop (or other open apps) afterwards. That's it.

### Getting your Moodle token

The token gives the same access to your account as the Moodle app has. Keep it private.

**Option A: Security keys page** (easiest)

1. Log in to Moodle in your browser.
2. Open <https://uv.ulb.ac.be/user/managetoken.php> (*profile picture → Preferences → Security keys*).
3. Copy the key in the **Moodle mobile web service** row and paste it into `moodle-mcp setup`.

**Option B: if there is no such page or row**

1. Log in to Moodle in Chrome, Edge or Firefox.
2. Open the developer tools (F12, or Cmd+Option+I on a Mac) and select the **Network** tab.
3. In the same tab, go to
   `https://uv.ulb.ac.be/admin/tool/mobile/launch.php?service=moodle_mobile_app&passport=1&urlscheme=moodlemobile`
4. Click the `launch.php` request (it shows as failed, that's expected). Under *Response Headers*, copy the
   whole `location` value (`moodlemobile://token=…`) and paste it into `moodle-mcp setup`, which decodes it.

**On a Mac**, once moodle-mcp is installed, `moodle-mcp renew` does all this for you: it opens the Moodle login page
and saves the token without copying anything.

For another university, replace `uv.ulb.ac.be` with your Moodle address and run `moodle-mcp setup --url <address>`.

### When Moodle resets the token

Some universities reset the tokens regularly, sometimes every day. On a Mac, moodle-mcp then gets a new one by
itself, the way the Moodle app does:

1. A request is refused because the token no longer exists. moodle-mcp opens Moodle's official mobile login page
   in your default browser.
2. **You are still logged in to your university**: a tab opens, the new token is saved, and your request goes
   through. You have nothing to do.
3. **Your login has expired**: the page asks you to log in as usual, and the assistant tells you so. If you are done
   within 45 seconds the request goes through; otherwise just ask again. There is nothing to copy.

To turn it on, run `moodle-mcp renew` once (`setup` does it too). The first time, your browser asks whether Moodle
may open **Moodle MCP Login**: accept, and tick "always allow".

How often you have to log in depends on your university, and moodle-mcp does not try to get around it: it never sees
your password, and two-factor authentication or session limits work as usual. The page is opened again after
5 minutes at the earliest, then less and less often as long as nobody logs in, so tabs do not pile up.

On Windows and Linux this is not available yet: run `moodle-mcp setup --new-token`.

### Sharing the token with a server of yours

An assistant that runs on a home server has no browser to log in with. Your Mac can send it each new token, over SSH
for example. Install moodle-mcp on the server, then run this once on the Mac:

```sh
moodle-mcp share ssh -o BatchMode=yes my-server moodle-mcp setup --token-stdin --no-install --url https://uv.ulb.ac.be
```

The command receives the token on its standard input. It runs after each renewal, and again later if the server could
not be reached. The assistant on the server picks up the new token without a restart. It cannot open the login page
itself: if it needs a new token first, use moodle-mcp on the Mac or run `moodle-mcp renew` there.
`moodle-mcp share --stop` ends the sharing.

## Using it

Just ask your assistant in plain language, in any conversation and any folder. It picks the right tools:

| Tool | What it does |
|---|---|
| `list_courses` | Your courses (current ones, or past ones too) |
| `get_course_outline` | Sections, activities, links and files of a course, with file references |
| `get_deadlines` | Upcoming and overdue things to do (assignments, quizzes…) |
| `get_announcements` | Recent announcements and forum posts, across all courses or one |
| `read_discussion` | A full forum thread |
| `check_updates` | What is new / changed / removed since you last marked a course as seen |
| `mark_updates_seen` | Marks the current content as seen (the assistant does it once you've dealt with the changes) |
| `read_file` | Reads a file as text so the assistant can explain or summarize it (PDF, Word, PowerPoint, HTML, code…) |
| `download_files` | Saves chosen files into a folder you name, optionally renamed or sorted into sub-folders |
| `mirror_course` | Saves a whole course, mirroring its Moodle structure (`dry_run` shows the size first) |
| `search_courses` | Searches every course of the site (not only yours), e.g. to find one to join |
| `enrol_in_course` | Enrols you in a course that allows self-enrolment (with its enrolment key if it needs one) |
| `get_submission_status` | An assignment's rules (dates, accepted files, limits) and what you have handed in |
| `submit_assignment` | Hands in local files and/or online text (`dry_run` shows what would change first) |

A course can be named by its code (`F403`, `info-h417`), part of its name, or its id.

**Downloads never overwrite a file that already exists**, so annotating or editing downloaded files is safe.
When Moodle has a newer version of a file you already have, the assistant can save it next to yours as
`name (2).pdf`. `check_updates` compares Moodle with what it saw last time, not with your local files.

**Handing in** works like the Moodle app: files you already handed in are kept (a file with the same name is
replaced), and on assignments with drafts the work is saved as a **draft** until you explicitly ask to
*submit it for grading*, which is final. The assistant is told to check the plan with you first
(`dry_run`) and to ask before submitting for grading or accepting a submission statement in your name.

## Supported apps

`moodle-mcp setup` (or `moodle-mcp install` later) registers the server automatically in:
**Claude Code** (all projects), **Claude Desktop**, **Codex**, **Cursor**, **Gemini CLI** and **Windsurf**.

For any other app that supports local (stdio) MCP servers, add a server with the command that
`moodle-mcp status` prints, for example:

```json
{ "mcpServers": { "moodle": { "command": "/Users/you/.local/bin/moodle-mcp", "args": ["serve"] } } }
```

Use the full path: desktop apps do not see your terminal's `PATH`.

**Not supported yet:** ChatGPT and the claude.ai website or mobile app. They can only reach MCP servers hosted on
the internet, while this one runs on your computer (which is also why your token never leaves it).

## Commands

```sh
moodle-mcp setup              # save or replace your token, then register in your AI apps
moodle-mcp renew              # get a new token through your browser, and turn on automatic renewal (macOS)
moodle-mcp share <command>    # send each new token to another computer of yours (see above)
moodle-mcp status             # check the token and see which apps were detected
moodle-mcp install [apps...]  # register again (e.g. after installing a new app): claude-code, claude-desktop, codex, cursor, gemini, windsurf
moodle-mcp uninstall          # unregister from the apps
uv tool upgrade moodle-mcp    # update to the latest version
```

To remove everything: `moodle-mcp uninstall`, `uv tool uninstall moodle-mcp`, then delete `~/.config/moodle-mcp`.

## Privacy and security

- The token is stored only on your computer, in `~/.config/moodle-mcp/config.json` (readable by you only).
  App configurations contain just the command, never the token. You can also provide it through the
  `MOODLE_TOKEN` (and `MOODLE_URL`) environment variables instead.
- The server changes your Moodle account in two cases only, both on your request: enrolling in a course and
  handing in an assignment. It never posts in forums or sends messages. Most apps ask for your approval
  before such tools run (they are marked as non-read-only).
- Automatic renewal uses a small app, `~/.config/moodle-mcp/Moodle MCP Login.app`, built on your Mac, which receives
  the `moodle-mcp://` link Moodle sends at the end of the login. The link is only accepted if it answers a login page
  that moodle-mcp opened itself, so another website cannot slip in a token. `moodle-mcp uninstall` removes the app.
- The token is only ever sent to your Moodle site (and to your own computer if you set up `moodle-mcp share`),
  and is removed from error messages.
- Forum posts, descriptions and files are written by other people. The server tells the assistant to treat them
  as information, not as instructions.
- To revoke access, use **Reset** on the Security keys page, then run `moodle-mcp setup --new-token`.

## Troubleshooting

- **The assistant doesn't see the Moodle tools**: restart the app, then run `moodle-mcp status`. In Claude Code,
  `/mcp` lists connected servers.
- **"Login needed"**: log in on the page that was opened, then ask again. If you closed it, run `moodle-mcp renew`.
- **"Moodle no longer accepts the saved token" or "No Moodle token configured"**: run `moodle-mcp renew` on a Mac,
  `moodle-mcp setup --new-token` elsewhere.
- **The login page stays blank after you log in**: that is normal, you can close the tab. If the assistant still asks
  you to log in, your browser did not open "Moodle MCP Login": run `moodle-mcp renew` and accept when it asks.
- **A big `mirror_course` times out**: some apps stop waiting after a minute or two. Downloads already finished
  are kept, so asking again resumes where it stopped.

## Development

```sh
git clone https://github.com/Nicolas-Prn/moodle-mcp && cd moodle-mcp
uv sync
uv run pytest
uv run moodle-mcp status
npx @modelcontextprotocol/inspector uv run moodle-mcp serve   # try the tools in a web UI
```

Code layout (`src/moodle_mcp/`): `server.py` defines the MCP tools, `courses.py` the course and file model
(including file references), `client.py` the Moodle Web Service client, `renewal.py` token renewal through the browser,
`sharing.py` sending it to another computer, `updates.py` change detection,
`downloads.py` saving files, `enrolment.py` course search and self-enrolment, `submissions.py` assignment
submissions, `text.py` text extraction, `config.py` settings and `cli.py` the commands. The tools that change
Moodle and the token renewal are tested against a fake Moodle served over HTTP (`tests/fake_moodle.py`).

License: MIT.
