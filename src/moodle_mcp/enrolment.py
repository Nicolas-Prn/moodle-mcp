"""Finding courses across the whole site and self-enrolling in them."""
from __future__ import annotations

from .client import MoodleError
from .courses import Catalog, clean

# enrol_self_enrol_user warning codes meaning the enrolment key is missing or wrong (1 = cannot self-enrol).
_KEY_WARNINGS = {"2", "3", "4"}


def search(cat: Catalog, query: str, limit: int = 20) -> str:
    res = cat.m.call("core_course_search_courses", criterianame="search", criteriavalue=query,
                     page=0, perpage=max(1, min(limit, 100)))
    courses = res.get("courses") or []
    if not courses:
        return f"No course on {cat.m.url} matches {query!r}."
    enrolled = {c["id"] for c in cat.courses()}
    total = res.get("total") or len(courses)
    lines = [f"{total} course(s) match {query!r}" + (f", first {len(courses)} shown" if total > len(courses) else "") + ":"]
    for c in courses:
        methods = c.get("enrollmentmethods") or []
        if c["id"] in enrolled:
            state = "already enrolled"
        elif "self" in methods:
            state = "self-enrolment available"
        else:
            state = "no self-enrolment" + (f" (enrolment: {', '.join(methods)})" if methods else "")
        category = clean(c.get("categoryname"))
        lines.append(f"- {c['id']} | {c['shortname']} | {clean(c['fullname'])}"
                     + (f" | {category}" if category else "") + f" | {state}")
    return "\n".join(lines)


def enrol(cat: Catalog, course_id: int, key: str | None = None) -> str:
    if any(c["id"] == course_id for c in cat.courses()):
        c = cat.resolve(str(course_id))
        return f"Already enrolled in {c['shortname']} — {clean(c['fullname'])} (id {course_id})."
    methods = cat.m.call("core_enrol_get_course_enrolment_methods", courseid=course_id)
    if not any(m.get("type") == "self" for m in methods):
        kinds = sorted({m.get("type") for m in methods if m.get("type")})
        raise MoodleError(
            f"course {course_id} does not allow self-enrolment"
            + (f" (enrolment methods: {', '.join(kinds)})" if kinds else "")
            + "; the teacher or the faculty has to enrol the user."
        )
    res = cat.m.call("enrol_self_enrol_user", courseid=course_id, password=key or "")
    if not res.get("status"):
        warnings = res.get("warnings") or []
        why = "; ".join(clean(w.get("message")) for w in warnings) or "Moodle refused the enrolment"
        if any(str(w.get("warningcode")) in _KEY_WARNINGS for w in warnings):
            why += (" — the enrolment key is wrong; check it with the user" if key else
                    " — this course needs an enrolment key: ask the user for it (the teacher gives it), "
                    "then call again with enrolment_key")
        raise MoodleError(why)
    cat.forget("courses")
    try:
        c = cat.resolve(str(course_id))
        name = f"{c['shortname']} — {clean(c['fullname'])}"
    except MoodleError:
        name = f"course {course_id}"
    return f"Enrolled in {name} (id {course_id}). {cat.m.url}/course/view.php?id={course_id}"
