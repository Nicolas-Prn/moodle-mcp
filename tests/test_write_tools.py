"""Enrolment and assignment submission, end to end over HTTP against a fake Moodle (tests/fake_moodle.py)."""
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from moodle_mcp import server

from fake_moodle import TOKEN, State, serve


@pytest.fixture
def moodle(monkeypatch, tmp_path):
    state = State()
    httpd = serve(state)
    monkeypatch.setenv("MOODLE_URL", state.url)
    monkeypatch.setenv("MOODLE_TOKEN", TOKEN)
    monkeypatch.setattr(server, "_catalog", None)
    yield state
    httpd.shutdown()


@pytest.fixture
def work(tmp_path):
    (tmp_path / "report.pdf").write_bytes(b"new report")
    (tmp_path / "code.zip").write_bytes(b"zip")
    (tmp_path / "big.pdf").write_bytes(b"x" * 2000)
    (tmp_path / "slides.pptx").write_bytes(b"pptx")
    return tmp_path


def called(state, fn):
    return [p for f, p in state.calls if f == fn]


def test_search_courses(moodle):
    out = server.search_courses("f")
    assert "10 | INFO-F403 | Compilers | Sciences | already enrolled" in out
    assert "20 | MATH-F101 | Analysis | Sciences | self-enrolment available" in out
    assert "40 | CHEM-F301 | Chemistry | Sciences | no self-enrolment (enrolment: manual)" in out


def test_enrol(moodle):
    assert server.list_courses()  # fills the course cache
    assert "Enrolled in MATH-F101 — Analysis (id 20)" in server.enrol_in_course(20)
    assert "MATH-F101" in server.list_courses()  # cache refreshed
    assert "Already enrolled" in server.enrol_in_course(20)
    with pytest.raises(ToolError, match="needs an enrolment key"):
        server.enrol_in_course(30)
    with pytest.raises(ToolError, match="key is wrong"):
        server.enrol_in_course(30, "nope")
    assert "Enrolled in PHYS-F201" in server.enrol_in_course(30, "s3cret")
    with pytest.raises(ToolError, match="does not allow self-enrolment"):
        server.enrol_in_course(40)
    assert all(p.get("password") != "s3cret" for p in called(moodle, "enrol_self_enrol_user")[:-1])


def test_submission_status(moodle):
    out = server.get_submission_status("F403", "project")
    assert "files (max 3 file(s), up to 1000 B each, types: .pdf,.zip) and online text" in out
    assert "Statement to accept when submitting for grading: «This is my own work.»" in out
    assert "DRAFT" in out and "file «report.pdf» (10 B" in out and "online text: Link: https://git.example/p1" in out


def test_dry_run_changes_nothing(moodle, work):
    out = server.submit_assignment("F403", "9001", [str(work / "report.pdf"), str(work / "code.zip")], dry_run=True)
    assert "replace file «report.pdf»" in out and "add file «code.zip»" in out and "keep file «notes.pdf»" in out
    assert "NOT submitted for grading" in out
    assert not moodle.uploads and not called(moodle, "mod_assign_save_submission")


def test_submit_keeps_other_files_and_text(moodle, work):
    out = server.submit_assignment("F403", "Project 1", [str(work / "report.pdf"), str(work / "code.zip")])
    assert moodle.sub["files"] == {"notes.pdf": b"notes", "report.pdf": b"new report", "code.zip": b"zip"}
    assert moodle.sub["text"] == "<p>Link: https://git.example/p1</p>"  # sent back, so not erased
    assert moodle.sub["status"] == "draft" and "still a DRAFT" in out
    sent = [f["itemid"] for f, _ in moodle.uploads]  # one draft area: the first upload creates it
    assert sent[0] == "0" and len(sent) == 3 and len(set(sent[1:])) == 1 and sent[1] != "0"
    assert not called(moodle, "mod_assign_submit_for_grading")


def test_submit_replace_and_text(moodle, work):
    server.submit_assignment("F403", "9001", [str(work / "code.zip")], online_text="Hi <team>\n\nsecond",
                             existing_files="replace")
    assert moodle.sub["files"] == {"code.zip": b"zip"}
    assert moodle.sub["text"] == "<p>Hi &lt;team&gt;</p><p>second</p>"


def test_text_only_leaves_files(moodle):
    server.submit_assignment("F403", "9001", online_text="new link")
    save = called(moodle, "mod_assign_save_submission")[0]
    assert "plugindata[files_filemanager]" not in save  # Moodle then keeps the files as they are
    assert set(moodle.sub["files"]) == {"report.pdf", "notes.pdf"}


def test_checks_before_any_change(moodle, work):
    with pytest.raises(ToolError, match="limit is 1000 B"):
        server.submit_assignment("F403", "9001", [str(work / "big.pdf")])
    with pytest.raises(ToolError, match="type not accepted"):
        server.submit_assignment("F403", "9001", [str(work / "slides.pptx")])
    with pytest.raises(ToolError, match="at most 3 file"):
        (work / "a.zip").write_bytes(b"a")
        server.submit_assignment("F403", "9001", [str(work / "code.zip"), str(work / "a.zip")])
    with pytest.raises(ToolError, match="absolute"):
        server.submit_assignment("F403", "9001", ["report.pdf"])
    with pytest.raises(ToolError, match="no such file"):
        server.submit_assignment("F403", "9001", [str(work / "missing.pdf")])
    with pytest.raises(ToolError, match="requires accepting this statement"):
        server.submit_assignment("F403", "9001", [str(work / "report.pdf")], finalize=True)
    with pytest.raises(ToolError, match="nothing to do"):
        server.submit_assignment("F403", "9001")
    assert not moodle.uploads and not called(moodle, "mod_assign_save_submission")


def test_finalize(moodle, work):
    out = server.submit_assignment("F403", "9001", [str(work / "report.pdf")], finalize=True, accept_statement=True)
    assert moodle.sub["status"] == "submitted" and "submitted for grading" in out
    with pytest.raises(ToolError, match="does not allow changing"):
        server.submit_assignment("F403", "9001", [str(work / "code.zip")])


def test_no_drafts_submits_directly(moodle, work):
    moodle.assign["submissiondrafts"] = 0
    out = server.submit_assignment("F403", "9001", [str(work / "report.pdf")], dry_run=True)
    assert "hands the work in directly" in out
    server.submit_assignment("F403", "9001", [str(work / "report.pdf")])
    assert moodle.sub["status"] == "submitted"


def test_moodle_refusal_is_reported(moodle, work):
    moodle.canedit = False
    with pytest.raises(ToolError, match="does not allow changing"):
        server.submit_assignment("F403", "9001", [str(work / "report.pdf")])


def test_upload_name_and_token_scrubbing(moodle, work):
    odd = work / "rapport final é \"v2\".pdf"
    odd.write_bytes(b"pdf")
    server.submit_assignment("F403", "9001", [str(odd)], existing_files="replace")
    assert moodle.sub["files"] == {'rapport final é %22v2%22.pdf': b"pdf"}
    moodle.upload = lambda fields, name, data: {"error": f"quota exceeded for {fields['token']}"}
    with pytest.raises(ToolError) as e:
        server.submit_assignment("F403", "9001", [str(work / "code.zip")])
    assert "quota exceeded for <token>" in str(e.value) and TOKEN not in str(e.value)
