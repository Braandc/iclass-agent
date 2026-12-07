"""Stage 1 - Monitor: poll the LMS and notice new or changed homework."""

import hashlib
import json
from datetime import datetime, timezone

from agent import state


# Fingerprint of an assignment's content; if it changes, the instructor edited it.
def content_hash(detail: dict) -> str:
    key = json.dumps([detail.get("description"), detail.get("end_time"), detail.get("attachments")], ensure_ascii=False)
    return hashlib.sha256(key.encode()).hexdigest()[:16]


# Stage 1: look at every current course, save new homework, and re-process edited homework.
def poll(lms) -> list[int]:
    """One sweep over every course. Returns the ids that need (re)processing."""
    todo = []
    for course in lms.list_courses():
        for summary in lms.list_activities(course["id"]):
            if summary.get("type") != "homework":
                continue
            aid = summary["id"]
            known = state.get(aid)
            if known and known["lms_updated_at"] == summary["updated_at"]:
                continue  # nothing changed since last time: no need to download details

            detail = lms.get_activity(aid)
            h = content_hash(detail)
            row = dict(course_id=course["id"], course_name=course["name"], title=detail["title"],
                       end_time=detail["end_time"], lms_created_at=detail["created_at"],
                       lms_updated_at=detail["updated_at"], content_hash=h, detail=detail)

            if not known:
                state.upsert(aid, status="detected", **row)
                latency = (datetime.now(timezone.utc) - datetime.fromisoformat(detail["created_at"])).total_seconds()
                state.log(aid, "monitor", f"New assignment detected: '{detail['title']}' ({course['name']})",
                          {"detection_latency_s": round(latency, 1), "end_time": detail["end_time"]})
                todo.append(aid)
            elif known["content_hash"] != h:
                if known["status"] == "submitted":
                    state.upsert(aid, status="needs_review", **row)
                    state.log(aid, "monitor", "Instructor changed an assignment that was already submitted - "
                              "flagged for the student to check", {"old_end_time": known["end_time"]})
                else:
                    state.upsert(aid, status="detected", revisions=0, escalated=0, **row)
                    state.log(aid, "monitor", "Instructor updated the assignment (description or deadline) - "
                              "re-processing from the start", {"old_end_time": known["end_time"],
                                                               "new_end_time": detail["end_time"]})
                    todo.append(aid)
            else:
                state.upsert(aid, lms_updated_at=summary["updated_at"])
    return todo
