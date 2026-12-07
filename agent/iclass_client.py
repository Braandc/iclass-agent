"""Connector for the REAL TKU iClass (TronClass). Only this file and iclass_auth.py talk to iClass; the
rest of the agent never touches the network directly.

Endpoints (mapped with iclass_probe.py, GET only):
  /api/profile                                   -> user id
  /api/users/{uid}/courses                       -> courses (only current ones are used: end_date >= today)
  /api/courses/{cid}/activities                  -> activities (only type == "homework" with a future deadline)
  /api/activities/{aid}                          -> detail: title, data.description (HTML), end_time, uploads
  /api/uploads/{id}/blob                         -> attachment file (redirects to the file store)
  /api/activities/{aid}/students/{uid}/submission_list -> my submissions

Write path (taken from iClass's own front-end code):
  POST /api/uploads {name, size, ...}            -> {id, upload_url, storage_type, transcoder}
  PUT  upload_url                                -> the file (multipart "file"; raw body for S3+WRPC, then
                                                    POST /internal-api/upload/callback/{id})
  POST /api/course/activities/{aid}/submissions  -> {comment, uploads:[ids], is_draft, mode, ...}

The connector only submits when called by agent/submitter.py, which requires the student's explicit
confirmation in the dashboard. Nothing in the agent loop calls submit().
"""

import mimetypes

import html
import io
import re
from datetime import date, datetime, timezone

import requests

from agent.iclass_auth import ICLASS, LoginError, check, login
from agent.lms_client import LMSError


# Turn the HTML assignment description from iClass into plain text for the LLM.
def html_to_text(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>|</li>|</h\d>", "\n", s or "", flags=re.I)
    s = re.sub(r"<li[^>]*>", "- ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(s)).strip()


# Read the text out of an attachment or submitted file (.docx, .pptx, .pdf, .txt).
def extract_text(name: str, blob: bytes) -> str:
    low = name.lower()
    try:
        if low.endswith(".docx"):
            from docx import Document
            doc = Document(io.BytesIO(blob))
            parts = [p.text for p in doc.paragraphs]
            for t in doc.tables:
                for row in t.rows:
                    parts.append(" | ".join(c.text for c in row.cells))
            return "\n".join(p for p in parts if p.strip())
        if low.endswith(".pptx"):
            from pptx import Presentation
            prs = Presentation(io.BytesIO(blob))
            parts = []
            for i, slide in enumerate(prs.slides, 1):
                parts.append(f"## Slide {i}")
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        parts += [p.text for p in shape.text_frame.paragraphs if p.text.strip()]
                if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
                    parts.append("Notes: " + slide.notes_slide.notes_text_frame.text)
            return "\n".join(parts)
        if low.endswith(".pdf"):
            from pypdf import PdfReader
            return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(blob)).pages)
        if low.endswith((".txt", ".md", ".csv")):
            return blob.decode("utf-8", errors="replace")
    except Exception as e:
        return f"[Could not read {name}: {e}]"
    return f"[{name}: file type not readable by the agent - the student should open it]"


# Connector to the real iClass (TronClass) REST API. Every iClass request goes through this class.
class RealTronClassClient:
    # Remember the session and log in (or use the ICLASS_SESSION cookie fallback).
    def __init__(self, base_url: str = ICLASS, timeout: float = 20):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self._login()
        self._uploads: dict[str, int] = {}  # attachment name -> upload id

    # Log in and fetch the student's profile (user id is needed for the submission endpoints).
    def _login(self):
        try:
            self.s = login()
            self.uid = check(self.s)["id"]
        except (LoginError, requests.RequestException) as e:
            raise LMSError(f"iClass login failed: {e}") from e

    # GET helper: calls the API, re-logs in once if the session expired, raises LMSError on failure.
    def _get(self, path: str, **kw):
        for attempt in range(2):
            try:
                r = self.s.get(self.base + path, timeout=self.timeout, **kw)
            except requests.RequestException as e:
                raise LMSError(f"Cannot reach iClass: {e}") from e
            if r.status_code == 401 and attempt == 0:
                self._login()  # session expired: log in again once
                continue
            if r.status_code >= 400:
                raise LMSError(f"iClass returned {r.status_code} for {path}")
            return r

    # Current courses only (end date today or later).
    def list_courses(self) -> list[dict]:
        today = date.today().isoformat()
        cs = self._get(f"/api/users/{self.uid}/courses").json()["courses"]
        return [{"id": c["id"], "name": c["name"], "code": c.get("course_code")}
                for c in cs if (c.get("end_date") or "9999") >= today]

    # Homework in one course that still has a future deadline.
    def list_activities(self, course_id: int) -> list[dict]:
        now = datetime.now(timezone.utc)
        out = []
        for a in self._get(f"/api/courses/{course_id}/activities").json()["activities"]:
            if a.get("type") != "homework" or not a.get("end_time"):
                continue
            if datetime.fromisoformat(a["end_time"]) <= now:
                continue  # only upcoming work; past homework is not the agent's business
            out.append({"id": a["id"], "course_id": course_id, "title": a.get("title", ""), "type": "homework",
                        "end_time": a["end_time"], "created_at": a.get("created_at"),
                        "updated_at": a.get("updated_at") or a.get("created_at")})
        return out

    # Full details of one homework: description, attachments, group/resubmission flags.
    def get_activity(self, activity_id: int) -> dict:
        a = self._get(f"/api/activities/{activity_id}").json()
        uploads = a.get("uploads") or []
        for u in uploads:
            self._uploads[u["name"]] = u["id"]
        data = a.get("data") or {}
        return {
            "id": a["id"], "course_id": a["course_id"], "title": a.get("title", ""), "type": "homework",
            "description": html_to_text(data.get("description", "")) or "(no description)",
            "end_time": a["end_time"], "created_at": a.get("created_at"),
            "updated_at": a.get("updated_at") or a.get("created_at"),
            "attachments": [u["name"] for u in uploads if u.get("allow_download", True)],
            "submit_type": "file" if data.get("homework_type") == "file_upload" else "text",
            "submit_by_group": a.get("submit_by_group", False),
            "is_resubmit_open": a.get("is_resubmit_open", False),
            "group_id": a.get("group_id"),
            "source": "iclass",
        }

    # Download an attachment by name (the blob URL redirects to file storage).
    def get_file(self, name: str) -> str:
        uid = self._uploads.get(name)
        if uid is None:
            raise LMSError(f"Unknown attachment {name}")
        r = self._get(f"/api/uploads/{uid}/blob", allow_redirects=True)
        return extract_text(name, r.content)[:20000]

    # All submissions (including drafts) the student has made for one homework.
    def list_submissions(self, activity_id: int) -> list[dict]:
        return self._get(f"/api/activities/{activity_id}/students/{self.uid}/submission_list").json().get("list", [])

    # ---- write path -------------------------------------------------------------------
    # Download a file by its upload id (used to re-check what iClass actually received).
    def download_upload(self, upload_id: int) -> bytes:
        return self._get(f"/api/uploads/{upload_id}/blob", allow_redirects=True).content

    # POST helper with the same error handling as _get.
    def _post(self, path: str, payload: dict):
        for attempt in range(2):
            try:
                r = self.s.post(self.base + path, json=payload, timeout=60)
            except requests.RequestException as e:
                raise LMSError(f"Cannot reach iClass: {e}") from e
            if r.status_code == 401 and attempt == 0:
                self._login()
                continue
            if r.status_code >= 400:
                raise LMSError(f"iClass refused {path} ({r.status_code}): {r.text[:300]}")
            return r.json() if r.content else {}

    def upload_file(self, name: str, data: bytes) -> int:
        """Two steps, like the iClass web page: register the upload, then send the bytes to storage."""
        meta = self._post("/api/uploads", {"name": name, "size": len(data), "is_scorm": False,
                                            "is_wmpkg": False, "is_marked_attachment": False})
        url, storage, uid = meta.get("upload_url"), meta.get("storage_type"), meta.get("id")
        if not url or not uid:
            raise LMSError(f"iClass did not return an upload address: {str(meta)[:200]}")
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        try:
            if storage == "QINIU":
                raise LMSError("This iClass uses block uploads (QINIU), which the agent does not support yet.")
            if storage == "S3" and meta.get("transcoder") == "WRPC":
                r = requests.put(url, data=data, headers={"Content-Type": ctype}, timeout=120)
                r.raise_for_status()
                self._post(f"/internal-api/upload/callback/{uid}", {"file_key": uid})
            else:
                r = self.s.put(url, files={"file": (name, data, ctype)}, timeout=120)
                r.raise_for_status()
        except requests.RequestException as e:
            raise LMSError(f"Uploading the file to iClass storage failed: {e}") from e
        return uid

    def submit(self, activity_id: int, upload_ids: list[int], comment: str = "", draft: bool = False,
               mode: str = "normal") -> dict:
        """Hand in (or save as draft) a homework submission with already-uploaded files."""
        payload = {"comment": comment, "uploads": upload_ids, "slides": [], "is_draft": draft, "mode": mode,
                   "other_resources": [], "uploads_in_rich_text": []}
        return self._post(f"/api/course/activities/{activity_id}/submissions", payload)

    def get_my_submission(self, activity_id: int, group_id: int | None = None) -> dict | None:
        """The current (non-draft) submission as iClass sees it, or None."""
        path = (f"/api/activities/{activity_id}/groups/{group_id}/submission" if group_id
                else f"/api/course/activities/{activity_id}/students/{self.uid}/submission")
        try:
            data = self._get(path).json()
        except LMSError:
            return None
        sub = data.get("submission", data) if isinstance(data, dict) else None
        return sub or None
