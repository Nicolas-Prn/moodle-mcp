"""A tiny in-process Moodle imitation, served over HTTP, for testing the tools that write to Moodle.

It implements the web service functions, `webservice/upload.php` and `webservice/pluginfile.php` the way
Moodle does for the cases the tests need (notably: saving a submission rewrites every enabled plugin, so an
online text that is not sent back is erased).
"""
from __future__ import annotations

import email.parser
import email.policy
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

TOKEN = "0123456789abcdef0123456789abcdef"


def conf(plugin, name, value):
    return {"plugin": plugin, "subtype": "assignsubmission", "name": name, "value": str(value)}


class State:
    def __init__(self):
        self.userid = 7
        self.calls: list[tuple[str, dict]] = []
        self.enrolled = [{"id": 10, "shortname": "INFO-F403", "fullname": "Compilers", "enddate": 0}]
        self.site_courses = {
            10: {"methods": ["self"], "key": ""},
            20: {"methods": ["self"], "key": "", "shortname": "MATH-F101", "fullname": "Analysis"},
            30: {"methods": ["self"], "key": "s3cret", "shortname": "PHYS-F201", "fullname": "Physics"},
            40: {"methods": ["manual"], "key": "", "shortname": "CHEM-F301", "fullname": "Chemistry"},
        }
        self.assign = {
            "id": 501, "cmid": 9001, "course": 10, "name": "Project 1", "duedate": 1_900_000_000,
            "allowsubmissionsfromdate": 0, "cutoffdate": 0, "submissiondrafts": 1, "teamsubmission": 0,
            "requiresubmissionstatement": 1, "submissionstatement": "<p>This is my own work.</p>",
            "configs": [conf("file", "enabled", 1), conf("file", "maxfilesubmissions", 3),
                        conf("file", "maxsubmissionsizebytes", 1000), conf("file", "filetypeslist", ".pdf,.zip"),
                        conf("onlinetext", "enabled", 1)],
            "introattachments": [],
        }
        self.sub = {"status": "draft", "files": {"report.pdf": b"old report", "notes.pdf": b"notes"},
                    "text": "<p>Link: https://git.example/p1</p>", "format": 1}
        self.canedit = True
        self.drafts: dict[int, dict[str, bytes]] = {}

    # --- web service functions -------------------------------------------------------------------
    def ws(self, fn: str, p: dict) -> object:
        self.calls.append((fn, p))
        if fn == "core_webservice_get_site_info":
            return {"sitename": "Fake", "fullname": "Student", "userid": self.userid}
        if fn == "core_enrol_get_users_courses":
            return self.enrolled
        if fn == "core_course_search_courses":
            q = p["criteriavalue"].lower()
            hits = [{"id": cid, "shortname": c.get("shortname", "INFO-F403"), "fullname": c.get("fullname", "Compilers"),
                     "categoryname": "Sciences", "enrollmentmethods": c["methods"]}
                    for cid, c in self.site_courses.items()
                    if q in (c.get("shortname", "INFO-F403") + c.get("fullname", "Compilers")).lower()]
            return {"total": len(hits), "courses": hits, "warnings": []}
        if fn == "core_enrol_get_course_enrolment_methods":
            return [{"id": 1, "courseid": int(p["courseid"]), "type": m, "name": m, "status": "1"}
                    for m in self.site_courses[int(p["courseid"])]["methods"]]
        if fn == "enrol_self_enrol_user":
            c = self.site_courses[int(p["courseid"])]
            if c["key"] and p.get("password") != c["key"]:
                return {"status": False, "warnings": [{"item": "instance", "itemid": 1, "warningcode": "4",
                                                       "message": "Incorrect enrolment key, please try again"}]}
            self.enrolled.append({"id": int(p["courseid"]), "shortname": c["shortname"], "fullname": c["fullname"],
                                  "enddate": 0})
            return {"status": True, "warnings": []}
        if fn == "mod_assign_get_assignments":
            return {"courses": [{"id": 10, "assignments": [self.assign]}], "warnings": []}
        if fn == "mod_assign_get_submission_status":
            files = [{"filename": n, "filepath": "/", "filesize": len(b), "timemodified": 1_800_000_000,
                      "fileurl": f"{self.url}/webservice/pluginfile.php/5/assignsubmission_file/submission_files/77/{quote(n)}"}
                     for n, b in self.sub["files"].items()]
            sub = {"id": 77, "status": self.sub["status"], "timemodified": 1_800_000_000, "plugins": [
                {"type": "file", "name": "File submissions", "fileareas": [{"area": "submission_files", "files": files}]},
                {"type": "onlinetext", "name": "Online text", "fileareas": [], "editorfields": [
                    {"name": "onlinetext", "description": "", "text": self.sub["text"], "format": self.sub["format"]}]},
            ]}
            return {"lastattempt": {"submission": sub, "submissionsenabled": True, "locked": False,
                                    "canedit": self.canedit and self.sub["status"] != "submitted",
                                    "cansubmit": self.sub["status"] == "draft", "gradingstatus": "notgraded"},
                    "warnings": []}
        if fn == "mod_assign_save_submission":
            if not self.canedit:
                return [{"item": "", "warningcode": "couldnotsavesubmission", "message": "Due date reached"}]
            itemid = p.get("plugindata[files_filemanager]")
            if itemid:
                self.sub["files"] = dict(self.drafts[int(itemid)])
            # Like Moodle: the online text plugin always saves, from whatever was sent (nothing → empty).
            self.sub["text"] = p.get("plugindata[onlinetext_editor][text]", "")
            self.sub["format"] = int(p.get("plugindata[onlinetext_editor][format]", 1))
            self.sub["status"] = "draft" if self.assign["submissiondrafts"] else "submitted"
            return []
        if fn == "mod_assign_submit_for_grading":
            if self.assign["requiresubmissionstatement"] and p.get("acceptsubmissionstatement") not in ("1", "True"):
                return [{"item": "", "warningcode": "couldnotsubmitforgrading", "message": "statement not accepted"}]
            self.sub["status"] = "submitted"
            return []
        return {"exception": "webservice_access_exception", "errorcode": "accessexception", "message": fn}

    def upload(self, fields: dict, filename: str, data: bytes) -> object:
        itemid = int(fields.get("itemid") or 0) or (max(self.drafts, default=1000) + 1)
        area = self.drafts.setdefault(itemid, {})
        if filename in area:
            return [{"filename": filename, "errortype": "filenameexist", "error": "File exists"}]
        area[filename] = data
        return [{"component": "user", "filearea": "draft", "itemid": itemid, "filename": filename, "filepath": "/"}]


def serve(state: State):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj, ctype="application/json"):
            body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            path = urlparse(self.path).path
            if path == "/webservice/rest/server.php":
                p = {k: v[0] for k, v in parse_qs(raw.decode(), keep_blank_values=True).items()}
                if p.pop("wstoken") != TOKEN:
                    return self._send({"exception": "x", "errorcode": "invalidtoken", "message": "Invalid token"})
                fn = p.pop("wsfunction")
                p.pop("moodlewsrestformat")
                return self._send(state.ws(fn, p))
            if path == "/webservice/upload.php":
                msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                    b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw)
                fields, files = {}, []
                for part in msg.iter_parts():
                    name = part.get_param("name", header="content-disposition")
                    if part.get_filename() is not None:
                        files.append((part.get_filename(), part.get_payload(decode=True)))
                    else:
                        fields[name] = part.get_content().strip()
                if fields.get("token") != TOKEN:
                    return self._send({"error": "Invalid token", "errorcode": "invalidtoken"})
                assert len(files) == 1 and fields["filearea"] == "draft"
                state.uploads.append((fields, files[0]))
                return self._send(state.upload(fields, *files[0]))
            self.send_error(404)

        def do_GET(self):
            u = urlparse(self.path)
            if parse_qs(u.query).get("token") != [TOKEN]:
                return self._send({"error": "x", "errorcode": "invalidtoken"})
            name = unquote(u.path.rsplit("/", 1)[-1])
            return self._send(state.sub["files"][name], "application/octet-stream")

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.url = f"http://127.0.0.1:{httpd.server_address[1]}"
    state.uploads = []
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return httpd
