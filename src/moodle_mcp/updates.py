"""What changed on Moodle since the user last marked their courses as seen.

The comparison is against a snapshot of Moodle *metadata* (sections, modules, files with date/size,
assignments, forum discussions) stored in `state.json`, never against local files, so files downloaded
and then edited locally never show up as changes.
"""
from __future__ import annotations

import hashlib
import json

from .config import STATE_FILE
from .courses import Catalog, clean


def _h(text: str | None) -> str:
    return hashlib.sha1((text or "").encode()).hexdigest()[:12]


def snapshot_course(cat: Catalog, cid: int) -> dict:
    items: dict[str, dict] = {}
    for s in cat.contents(cid):
        sname = clean(s["name"])
        items[f"section:{s['id']}"] = {"what": f"section «{sname}»", "sig": [sname, _h(s.get("summary"))]}
        for mod in s.get("modules", []):
            name = clean(mod["name"])
            where = f"«{sname}» › {mod['modname']} «{name}»"
            items[f"mod:{mod['id']}"] = {
                "what": where, "sig": [name, s["id"], _h(mod.get("description")), mod.get("uservisible")],
            }
            for c in mod.get("contents", []):
                path = f"{c.get('filepath') or '/'}{c['filename']}"
                items[f"file:{mod['id']}:{path}"] = {
                    "what": f"{where} › {path.lstrip('/')}", "ref": f"{mod['id']}{path}" if c["type"] == "file" else None,
                    "sig": [c.get("timemodified"), c.get("filesize"), c.get("fileurl") if c["type"] == "url" else None],
                }
    for a in cat.assignments(cid):
        items[f"assign:{a['cmid']}"] = {
            "what": f"assignment «{clean(a['name'])}» (statement or due date)",
            "sig": [_h(a.get("intro")), a.get("duedate")],
        }
        for f in a.get("introattachments", []):
            path = f"{f.get('filepath') or '/'}{f['filename']}"
            items[f"assignfile:{a['cmid']}:{path}"] = {
                "what": f"assignment «{clean(a['name'])}» › {path.lstrip('/')}", "ref": f"{a['cmid']}{path}",
                "sig": [f.get("timemodified"), f.get("filesize")],
            }
    for forum in cat.forums([cid]):
        for d in cat.discussions(forum["id"]):
            att = d.get("attachments") or []
            items[f"post:{d['discussion']}"] = {
                "what": f"forum «{clean(forum['name'])}» › «{clean(d['name'])}»"
                        + (f" ({len(att)} attachment(s))" if att else ""),
                "sig": [d.get("timemodified"), len(att)],
            }
    return items


def _load() -> dict:
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}


def _key(cat: Catalog) -> str:
    site = cat.site()
    return f"{cat.m.url}#{site['userid']}"


def stored(cat: Catalog) -> dict:
    return _load().get(_key(cat), {})


def save(cat: Catalog, courses: dict[str, dict]) -> None:
    """Merge course snapshots into the state file (other courses keep their previous snapshot)."""
    state = _load()
    state.setdefault(_key(cat), {}).update(courses)
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(STATE_FILE)


def diff(before: dict, after: dict) -> list[str]:
    lines = [f"+ new      {v['what']}" + (f"  [`{v['ref']}`]" if v.get("ref") else "")
             for k, v in after.items() if k not in before]
    lines += [f"~ changed  {v['what']}" + (f"  [`{v['ref']}`]" if v.get("ref") else "")
              for k, v in after.items() if k in before and before[k]["sig"] != v["sig"]]
    lines += [f"- removed  {v['what']}" for k, v in before.items() if k not in after]
    return lines
