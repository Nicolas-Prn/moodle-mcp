"""Saving Moodle files to disk. Existing files are never overwritten: they may have been edited locally."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .client import Moodle
from .courses import MoodleFile, clean, fmt_size


def safe(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", clean(name)).strip().rstrip(".")
    return name[:150] or "_"


def dest_root(dest_dir: str) -> Path:
    root = Path(dest_dir).expanduser()
    if not root.is_absolute():
        raise ValueError(f"dest_dir must be an absolute path (or start with ~), got {dest_dir!r}")
    return root


def relative(path: str) -> Path:
    """A user/model supplied relative path, refused if it could escape the destination folder."""
    parts = PurePosixPath(path.replace("\\", "/")).parts
    if not parts or path.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", path) or ".." in parts:
        raise ValueError(f"save_as paths must be relative and stay inside dest_dir, got {path!r}")
    return Path(*[safe(p) for p in parts])


def module_path(f: MoodleFile) -> Path:
    """`<path inside the module>/<filename>`, as on Moodle."""
    return Path(*[safe(p) for p in f.filepath.split("/") if p], safe(f.filename))


def mirror_path(f: MoodleFile, single_file_module: bool) -> Path:
    section = safe(f"{f.section_num:02d} {f.section}") if f.section_num >= 0 else safe(f.section)
    if single_file_module and f.module_type == "resource":
        return Path(section, safe(f.filename))
    return Path(section, safe(f.module), module_path(f))


def _free_name(path: Path) -> Path:
    for i in range(2, 1000):
        candidate = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(path)


@dataclass
class Job:
    file: MoodleFile
    target: Path
    status: str = ""


def run(moodle: Moodle, jobs: list[Job], on_conflict: str = "skip", workers: int = 4) -> list[Job]:
    def one(job: Job) -> Job:
        if job.target.exists():
            if on_conflict != "rename":
                job.status = "exists"
                return job
            job.target = _free_name(job.target)
        try:
            moodle.download(job.file.url, job.target)
            job.status = "downloaded"
        except FileExistsError:
            job.status = "exists"
        except Exception as e:  # reported per file, the others still go through
            job.status = f"error: {e}"
        return job

    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(one, jobs))


def report(jobs: list[Job], root: Path) -> str:
    done = [j for j in jobs if j.status == "downloaded"]
    exists = [j for j in jobs if j.status == "exists"]
    errors = [j for j in jobs if j.status.startswith("error")]
    lines = [f"Destination: {root}",
             f"{len(done)} downloaded ({fmt_size(sum(j.target.stat().st_size for j in done))}), "
             f"{len(exists)} already present (left untouched), {len(errors)} failed."]
    for label, group in (("Downloaded", done), ("Already present", exists)):
        if group:
            lines.append(f"\n{label}:")
            lines += [f"- {j.target.relative_to(root)}" for j in group[:200]]
            if len(group) > 200:
                lines.append(f"- … and {len(group) - 200} more")
    if errors:
        lines.append("\nFailed:")
        lines += [f"- `{j.file.ref}` → {j.status}" for j in errors]
    if exists:
        lines.append("\nExisting files are never overwritten. If Moodle has a newer version, retry with "
                     "on_conflict='rename' to save it next to the local copy.")
    return "\n".join(lines)
