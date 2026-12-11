"""Course lookup, the per-course file index and the outline shown to the model.

A file is addressed by a *ref*, stable across calls and readable by the model:
- `<cmid>/<path in module>/<filename>` for files of a course module (resource, folder, page, assignment
  statement attachments...), e.g. `1659536/Lab 1.pdf` or `1659536/_book/index.html`;
- `post-<postid>/<filename>` for forum post attachments;
- a full `https://<moodle>/.../pluginfile.php/...` URL for files only linked from HTML text.
"""
from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import unquote

from .client import Moodle, MoodleError
from .text import html_to_text

_TTL = 600


def clean(name: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(name or "")).strip()


def fmt_size(n: int | None) -> str:
    n = n or 0
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def fmt_date(ts: int | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "?"


@dataclass(frozen=True)
class MoodleFile:
    ref: str
    filename: str
    url: str
    size: int
    modified: int
    section_num: int
    section: str
    module: str
    module_type: str
    filepath: str  # folder inside the module, "/" for the root


class Catalog:
    """Cached view of the user's courses."""

    def __init__(self, moodle: Moodle):
        self.m = moodle
        self._cache: dict[Any, tuple[float, Any]] = {}

    def _cached(self, key: Any, fn: str, **params: Any) -> Any:
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < _TTL:
            return hit[1]
        value = self.m.call(fn, **params)
        self._cache[key] = (time.time(), value)
        return value

    def forget(self, key: Any) -> None:
        """Drop a cached answer after changing it on Moodle (e.g. "courses" after an enrolment)."""
        self._cache.pop(key, None)

    def site(self) -> dict:
        return self._cached("site", "core_webservice_get_site_info")

    def courses(self) -> list[dict]:
        uid = self.site()["userid"]
        return self._cached("courses", "core_enrol_get_users_courses", userid=uid)

    def contents(self, cid: int) -> list[dict]:
        return self._cached(("contents", cid), "core_course_get_contents", courseid=cid)

    def assignments(self, cid: int) -> list[dict]:
        res = self._cached(("assign", cid), "mod_assign_get_assignments", courseids=[cid])
        return [a for c in res["courses"] for a in c["assignments"]]

    def forums(self, cids: list[int]) -> list[dict]:
        return self._cached(("forums", tuple(cids)), "mod_forum_get_forums_by_courses", courseids=cids)

    def discussions(self, forum_id: int, perpage: int = 50) -> list[dict]:
        res = self._cached(
            ("disc", forum_id, perpage), "mod_forum_get_forum_discussions", forumid=forum_id, perpage=perpage,
        )
        return res["discussions"]

    @staticmethod
    def is_current(course: dict) -> bool:
        end = course.get("enddate") or 0
        return not end or end > time.time()

    def resolve(self, query: str | int) -> dict:
        """Find a course by id, short name, code fragment ("F403", "info-h417") or name fragment."""
        courses = self.courses()
        q = str(query).strip()
        if q.isdigit():
            for c in courses:
                if c["id"] == int(q):
                    return c
            raise MoodleError(f"not enrolled in a course with id {q}; call list_courses")
        norm = lambda s: re.sub(r"[\s_\-]+", "", (s or "").lower())
        for field in ("shortname", "idnumber"):
            exact = [c for c in courses if norm(c.get(field)) == norm(q)]
            if len(exact) == 1:
                return exact[0]
        hits = [c for c in courses if norm(q) in norm(c.get("shortname")) or norm(q) in norm(clean(c.get("fullname")))]
        if len(hits) > 1:
            current = [c for c in hits if self.is_current(c)]
            hits = current or hits
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise MoodleError(f"no enrolled course matches {q!r}; call list_courses")
        names = "; ".join(f"{c['id']} {c['shortname']}" for c in hits[:10])
        raise MoodleError(f"{q!r} matches several courses ({names}); pass the course id")

    def files(self, cid: int, forums: bool = True) -> list[MoodleFile]:
        out: list[MoodleFile] = []
        by_cmid: dict[int, tuple[dict, dict]] = {}
        for s in self.contents(cid):
            for mod in s.get("modules", []):
                by_cmid[mod["id"]] = (s, mod)
                for c in mod.get("contents", []):
                    if c.get("type") != "file":
                        continue
                    fp = c.get("filepath") or "/"
                    out.append(MoodleFile(
                        f"{mod['id']}{fp}{c['filename']}", c["filename"], c["fileurl"], c.get("filesize") or 0,
                        c.get("timemodified") or 0, s["section"], clean(s["name"]), clean(mod["name"]),
                        mod["modname"], fp,
                    ))
        for a in self.assignments(cid):
            s, mod = by_cmid.get(a["cmid"], ({"section": 0, "name": "?"}, {"name": a["name"]}))
            for f in a.get("introattachments", []):
                fp = f.get("filepath") or "/"
                out.append(MoodleFile(
                    f"{a['cmid']}{fp}{f['filename']}", f["filename"], f["fileurl"], f.get("filesize") or 0,
                    f.get("timemodified") or 0, s["section"], clean(s["name"]), clean(a["name"]), "assign", fp,
                ))
        if forums:
            for forum in self.forums([cid]):
                for d in self.discussions(forum["id"]):
                    for f in d.get("attachments") or []:
                        out.append(MoodleFile(
                            f"post-{d['id']}/{f['filename']}", f["filename"], f["fileurl"], f.get("filesize") or 0,
                            f.get("timemodified") or d.get("modified") or 0, -1, f"Forum: {clean(forum['name'])}",
                            clean(d["name"]), "forum", "/",
                        ))
        return out

    def file(self, cid: int, ref: str) -> MoodleFile:
        ref = ref.strip()
        if ref.startswith(("http://", "https://")):
            if not self.m.owns(ref) or "pluginfile.php" not in ref:
                raise MoodleError(f"only files hosted on {self.m.url} (pluginfile.php URLs) can be fetched")
            name = re.sub(r"\?.*$", "", ref).rsplit("/", 1)[-1]
            return MoodleFile(ref, unquote(name) or "file", ref, 0, 0, -1, "Linked", "", "url", "/")
        for f in self.files(cid, forums=ref.startswith("post-")):
            if f.ref == ref:
                return f
        raise MoodleError(f"no file {ref!r} in this course; refs come from get_course_outline")

    def outline(self, course: dict, module_id: int | None = None, max_files: int = 15) -> str:
        cid = course["id"]
        files = self.files(cid, forums=False)
        by_module: dict[int, list[MoodleFile]] = {}
        for f in files:
            by_module.setdefault(int(f.ref.split("/", 1)[0]), []).append(f)
        lines = [f"# {clean(course['fullname'])} (id {cid}, {course['shortname']})",
                 f"{self.m.url}/course/view.php?id={cid}", ""]
        found = module_id is None
        for s in self.contents(cid):
            mods = s.get("modules", [])
            if module_id is not None:
                mods = [mod for mod in mods if mod["id"] == module_id]
                if not mods:
                    continue
                found = True
            summary = html_to_text(s.get("summary"))
            if not mods and not summary:
                continue
            lines.append(f"## [{s['section']}] {clean(s['name'])}")
            if summary and module_id is None:
                lines.append(summary[:2000] + (" […]" if len(summary) > 2000 else ""))
            for mod in mods:
                lines += self._module_lines(mod, by_module.get(mod["id"], []), max_files if module_id is None else None)
            lines.append("")
        if not found:
            raise MoodleError(f"no module {module_id} in this course")
        return "\n".join(lines).strip()

    def _module_lines(self, mod: dict, files: list[MoodleFile], max_files: int | None) -> list[str]:
        name, kind = clean(mod["name"]), mod["modname"]
        head = f"- {kind} «{name}» (module {mod['id']})"
        if not mod.get("uservisible", True):
            why = html_to_text(mod.get("availabilityinfo"))
            return [head + " — not available" + (f": {why}" if why else "")]
        out = []
        if kind == "label":
            return [f"- label: {html_to_text(mod.get('description'))[:1500]}"]
        if kind == "url":
            link = next((c.get("fileurl") for c in mod.get("contents", []) if c.get("type") == "url"), None)
            return [head + (f" → {link}" if link else "")]
        dates = [d for d in mod.get("dates", []) if d.get("timestamp")]
        if dates:
            head += " — " + ", ".join(f"{clean(d.get('label')).rstrip(':')} {fmt_date(d['timestamp'])}" for d in dates)
        out.append(head)
        desc = html_to_text(mod.get("description"))
        if desc and kind not in ("resource", "folder"):
            out.append(f"  {desc[:600]}" + (" […]" if len(desc) > 600 else ""))
        shown = files if max_files is None else files[:max_files]
        for f in shown:
            out.append(f"  - `{f.ref}` ({fmt_size(f.size)}, {fmt_date(f.modified)})")
        if len(files) > len(shown):
            total = sum(f.size for f in files)
            out.append(f"  - … {len(files) - len(shown)} more files ({len(files)} total, {fmt_size(total)});"
                       f" call get_course_outline with module_id={mod['id']} to list them all")
        return out
