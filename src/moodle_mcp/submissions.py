"""Assignment submissions: the rules and current state of an assignment, and handing in files or text.

Handing in goes through the same steps as the Moodle app: each file is uploaded to the user's draft area
(`webservice/upload.php`), `mod_assign_save_submission` replaces the submission with that draft area, then,
only when asked, `mod_assign_submit_for_grading` turns a draft into a final submission.
"""
from __future__ import annotations

import html
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .client import MoodleError
from .courses import Catalog, clean, fmt_date, fmt_size
from .downloads import safe
from .text import html_to_text

STATUS = {
    "new": "nothing handed in yet",
    "draft": "DRAFT: saved but not submitted for grading",
    "submitted": "submitted for grading",
    "reopened": "reopened for a new attempt",
}
FORMAT_HTML = 1


@dataclass(frozen=True)
class Rules:
    files: bool
    text: bool
    max_files: int        # 0 = no limit set here
    max_bytes: int        # per file, 0 = course/site limit
    types: list[str]      # accepted extensions (".pdf"); empty = anything or types Moodle checks itself
    types_label: str
    drafts: bool          # submissions stay drafts until submitted for grading
    statement: str        # statement to accept when submitting for grading, "" if none

    @classmethod
    def of(cls, a: dict) -> Rules:
        def conf(plugin: str, name: str, default: str = "") -> str:
            for c in a.get("configs", []):
                if c.get("subtype") == "assignsubmission" and c.get("plugin") == plugin and c.get("name") == name:
                    return str(c.get("value") or "")
            return default

        label = conf("file", "filetypeslist").strip()
        tokens = [t.lower() for t in re.split(r"[\s,;]+", label) if t]
        return cls(
            files=conf("file", "enabled") == "1",
            text=conf("onlinetext", "enabled") == "1",
            max_files=int(conf("file", "maxfilesubmissions", "0") or 0),
            max_bytes=int(conf("file", "maxsubmissionsizebytes", "0") or 0),
            types=tokens if tokens and all(t.startswith(".") for t in tokens) else [],
            types_label=label,
            drafts=bool(a.get("submissiondrafts")),
            statement=html_to_text(a.get("submissionstatement")) if a.get("requiresubmissionstatement") else "",
        )


def find(cat: Catalog, cid: int, query: str | int) -> dict:
    """An assignment by module id (as in get_course_outline), assignment id, or name fragment."""
    assigns = cat.assignments(cid)
    q = str(query).strip()
    listing = "; ".join(f"module {a['cmid']} «{clean(a['name'])}»" for a in assigns[:25]) or "none"
    if q.isdigit():
        hit = next((a for a in assigns if a["cmid"] == int(q)), None) or next(
            (a for a in assigns if a["id"] == int(q)), None)
        if hit:
            return hit
        raise MoodleError(f"no assignment with id {q} in this course. Assignments: {listing}")
    norm = lambda s: re.sub(r"\s+", " ", clean(s).lower())
    hits = [a for a in assigns if norm(a["name"]) == norm(q)] or [a for a in assigns if norm(q) in norm(a["name"])]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise MoodleError(f"no assignment matches {q!r} in this course. Assignments: {listing}")
    names = "; ".join(f"module {a['cmid']} «{clean(a['name'])}»" for a in hits[:10])
    raise MoodleError(f"{q!r} matches several assignments ({names}); pass the module id")


def status(cat: Catalog, a: dict) -> tuple[dict, dict]:
    """(lastattempt, the submission that counts: the team's for team assignments)."""
    st = cat.m.call("mod_assign_get_submission_status", assignid=a["id"])
    last = st.get("lastattempt") or {}
    sub = (last.get("teamsubmission") if a.get("teamsubmission") else None) or last.get("submission") or {}
    return last, sub


def submitted_files(sub: dict) -> list[dict]:
    return [f for p in sub.get("plugins", []) if p.get("type") == "file"
            for area in p.get("fileareas", []) for f in area.get("files", [])]


def submitted_text(sub: dict) -> tuple[str, int]:
    for p in sub.get("plugins", []):
        if p.get("type") == "onlinetext":
            for field in p.get("editorfields", []):
                if field.get("name") == "onlinetext":
                    return field.get("text") or "", int(field.get("format") or FORMAT_HTML)
    return "", FORMAT_HTML


def _restore_embedded(text: str) -> str:
    # The API returns embedded images as absolute URLs; Moodle stores them as @@PLUGINFILE@@ references.
    return re.sub(r"https?://[^\"'\s]+?/pluginfile\.php/\d+/assignsubmission_onlinetext/submissions_onlinetext/\d+/",
                  "@@PLUGINFILE@@/", text)


def text_to_html(text: str) -> str:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    return "".join(f"<p>{html.escape(p).replace(chr(10), '<br>')}</p>" for p in paragraphs)


def describe(cat: Catalog, course: dict, a: dict, last: dict, sub: dict) -> list[str]:
    r = Rules.of(a)
    lines = [f"# «{clean(a['name'])}» (module {a['cmid']}) — {course['shortname']}",
             f"{cat.m.url}/mod/assign/view.php?id={a['cmid']}"]
    dates = [(label, a.get(k)) for label, k in
             (("opens", "allowsubmissionsfromdate"), ("due", "duedate"), ("cut-off", "cutoffdate"))]
    if last.get("extensionduedate"):
        dates.append(("extension until", last["extensionduedate"]))
    if any(ts for _, ts in dates):
        lines.append("Dates: " + ", ".join(f"{label} {fmt_date(ts)}" for label, ts in dates if ts))
    accepts = []
    if r.files:
        limits = [f"max {r.max_files} file(s)" if r.max_files else "",
                  f"up to {fmt_size(r.max_bytes)} each" if r.max_bytes else "",
                  f"types: {r.types_label}" if r.types_label else ""]
        accepts.append("files (" + ", ".join(x for x in limits if x) + ")" if any(limits) else "files")
    if r.text:
        accepts.append("online text")
    lines.append("Accepts: " + (" and ".join(accepts) if accepts else "no online submission (nothing to hand in here)"))
    if a.get("teamsubmission"):
        lines.append("Team submission: one submission for the whole group.")
    lines.append("Drafts: changes stay a draft until submitted for grading (finalize)." if r.drafts
                 else "No drafts: saving a submission hands it in directly.")
    if r.statement:
        lines.append(f"Statement to accept when submitting for grading: «{r.statement}»")
    lines.append("")
    lines.append(f"Current status: {STATUS.get(sub.get('status') or 'new', sub.get('status') or 'new')}"
                 + (f", last modified {fmt_date(sub.get('timemodified'))}" if sub.get("timemodified") else ""))
    if last.get("gradingstatus"):
        lines.append(f"Grading: {last['gradingstatus']}")
    for f in submitted_files(sub):
        lines.append(f"- file «{f['filename']}» ({fmt_size(f.get('filesize'))}, {fmt_date(f.get('timemodified'))})")
    text, _ = submitted_text(sub)
    if html_to_text(text):
        t = html_to_text(text)
        lines.append(f"- online text: {t[:500]}" + (" […]" if len(t) > 500 else ""))
    flags = [f"can edit: {'yes' if last.get('canedit') else 'no'}"]
    if r.drafts:
        flags.append(f"can submit for grading: {'yes' if last.get('cansubmit') else 'no'}")
    if last.get("locked"):
        flags.append("locked by the teacher")
    lines.append("(" + ", ".join(flags) + ")")
    return lines


def _local(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise ValueError(f"files must be absolute paths (or start with ~), got {path!r}")
    if not p.is_file():
        raise FileNotFoundError(f"no such file: {p}")
    return p


def submit(
    cat: Catalog,
    course: dict,
    a: dict,
    files: list[str],
    online_text: str | None,
    existing_files: str,
    finalize: bool,
    accept_statement: bool,
    dry_run: bool,
) -> str:
    if existing_files not in ("keep", "replace"):
        raise ValueError("existing_files must be 'keep' or 'replace'")
    r = Rules.of(a)
    last, sub = status(cat, a)
    changes = bool(files) or online_text is not None
    if not changes and not finalize:
        raise ValueError("nothing to do: pass files and/or online_text, or finalize=True to submit the current draft")
    if last.get("submissionsenabled") is False or not (r.files or r.text):
        raise MoodleError("this assignment does not accept online submissions")
    if changes and not last.get("canedit"):
        raise MoodleError(
            f"Moodle does not allow changing this submission now (status: {sub.get('status') or 'new'}"
            + (", locked" if last.get("locked") else "")
            + "). Usual reasons: already submitted for grading, cut-off date passed, or locked by the teacher.")
    if files and not r.files:
        raise MoodleError("this assignment does not accept files, only online text")
    if online_text is not None and not r.text:
        raise MoodleError("this assignment does not accept online text, only files")
    if finalize and r.drafts and r.statement and not accept_statement:
        raise MoodleError(
            f"submitting for grading requires accepting this statement: «{r.statement}». Nothing was changed. "
            "Show it to the user, and call again with accept_statement=True only if they accept it.")

    local = [_local(f) for f in dict.fromkeys(files)]
    names = [p.name for p in local]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ValueError(f"several files are named {', '.join(dupes)}; a submission cannot hold two files with the same name")
    current = submitted_files(sub)
    kept = [f for f in current if f["filename"] not in names] if files and existing_files == "keep" else []
    replaced = [f for f in current if f["filename"] in names] if files else []
    removed = [f for f in current if f not in kept and f not in replaced] if files else []
    if r.max_files and len(local) + len(kept) > r.max_files:
        raise MoodleError(
            f"this assignment accepts at most {r.max_files} file(s), the submission would hold {len(local) + len(kept)}"
            + (f" (kept: {', '.join(f['filename'] for f in kept)}; use existing_files='replace' to drop them)" if kept else ""))
    for p in local:
        if r.max_bytes and p.stat().st_size > r.max_bytes:
            raise MoodleError(f"{p.name} is {fmt_size(p.stat().st_size)}, the limit is {fmt_size(r.max_bytes)} per file")
        if r.types and p.suffix.lower() not in r.types:
            raise MoodleError(f"{p.name}: file type not accepted (accepted: {r.types_label})")

    plan = []
    for p in local:
        verb = "replace" if p.name in {f["filename"] for f in replaced} else "add"
        plan.append(f"- {verb} file «{p.name}» ({fmt_size(p.stat().st_size)}) from {p}")
    plan += [f"- keep file «{f['filename']}»" for f in kept]
    plan += [f"- REMOVE file «{f['filename']}»" for f in removed]
    if online_text is not None:
        plan.append(f"- set the online text ({len(online_text)} characters)"
                    + (", replacing the current one" if html_to_text(submitted_text(sub)[0]) else ""))
    if changes:
        plan.append("- save: hands the work in directly (no drafts on this assignment)" if not r.drafts else
                    "- save as a draft" + ("" if finalize else " (NOT submitted for grading)"))
    if finalize and r.drafts:
        plan.append("- submit for grading: final, the user cannot change it afterwards unless the teacher reopens it"
                    + (" (statement accepted)" if r.statement else ""))
    if dry_run:
        return "\n".join(describe(cat, course, a, last, sub) + ["", "Dry run, nothing changed. Would:"] + plan)

    if changes:
        plugindata: dict = {}
        if files:
            itemid = 0
            with tempfile.TemporaryDirectory(prefix="moodle-mcp-") as tmp:
                for f in kept:  # the draft area replaces the whole submission: put kept files back in it
                    copy = Path(tmp) / safe(f["filename"])
                    cat.m.download(f["fileurl"], copy)
                    itemid = cat.m.upload(copy, itemid, filename=f["filename"])
            for p in local:
                itemid = cat.m.upload(p, itemid)
            plugindata["files_filemanager"] = itemid
        if r.text:  # Moodle saves every enabled plugin: send the current text back, or it would be erased
            text, fmt = (text_to_html(online_text), FORMAT_HTML) if online_text is not None else submitted_text(sub)
            plugindata["onlinetext_editor"] = {"text": _restore_embedded(text), "format": fmt, "itemid": 0}
        warnings = cat.m.call("mod_assign_save_submission", assignmentid=a["id"], plugindata=plugindata)
        if warnings:
            raise MoodleError("Moodle refused the submission: " + "; ".join(clean(w.get("message")) for w in warnings))
    if finalize and r.drafts:
        last, sub = status(cat, a)
        if sub.get("status") != "submitted":
            warnings = cat.m.call("mod_assign_submit_for_grading", assignmentid=a["id"],
                                  acceptsubmissionstatement=bool(accept_statement))
            if warnings:
                raise MoodleError(("The changes were saved as a draft, but " if changes else "")
                                  + "Moodle refused to submit for grading: "
                                  + "; ".join(clean(w.get("message")) for w in warnings))
    last, sub = status(cat, a)
    out = ["Done. Moodle now shows:", ""] + describe(cat, course, a, last, sub)
    if sub.get("status") == "draft":
        out += ["", "This is still a DRAFT that teachers do not grade. To hand it in, call submit_assignment with "
                    "finalize=True once the user confirms."]
    return "\n".join(out)
