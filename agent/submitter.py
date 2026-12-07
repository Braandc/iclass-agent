"""Submitting through the agent, and checking what is in iClass.

  precheck()        - check the student's file(s) against the requirements (nothing is sent)
  submit()          - THE ONLY PLACE that sends work to iClass. Called from the dashboard after the
                      student ticks the confirmation box. Re-checks the policy gate, uploads, submits,
                      then reads the submission back from iClass and checks it again.
  check_in_iclass() - download what iClass actually has for an assignment and check it (used for
                      submissions the student made directly in iClass, and after our own submit)
"""

from agent import checker, policy, state
from agent.lms_client import LMSError
from agent.notify import notify


def latest_submission(lms, aid: int) -> dict | None:
    """Latest real (non-draft) submission in iClass, or None."""
    subs = [s for s in lms.list_submissions(aid) if not s.get("is_draft")]
    if not subs:
        return None
    latest = [s for s in subs if s.get("is_latest_version")]
    return (latest or sorted(subs, key=lambda s: s.get("submitted_at") or s.get("created_at") or ""))[-1]


# 'Check my work': run the checker on the student's files and save the report.
def precheck(lms, aid: int, files: list[tuple[str, bytes]]) -> dict:
    a = state.get(aid)
    already = latest_submission(lms, aid) is not None
    report = checker.check_submission(a, files, already_submitted=already)
    state.add_submission(aid, "precheck", report["files"], report["sha256"], report=report)
    state.log(aid, "check", f"Checked {', '.join(report['files']) or 'no file'}: {report['verdict']} "
              f"({report['fails']} problems, {report['warns']} to review)")
    return report


# The only code that hands work in: safety gate -> upload files -> submit (or save draft) ->
# read the submission back from iClass -> check what iClass received -> notify.
def submit(lms, aid: int, files: list[tuple[str, bytes]], confirmed: bool, uses_agent_draft: bool = False,
           draft: bool = False, comment: str = "") -> dict:
    """Returns {"ok", "message", "receipt", "post_report"}."""
    a = state.get(aid)
    already = latest_submission(lms, aid) is not None
    ok, why = policy.can_submit_now(a, [n for n, _ in files], uses_agent_draft, confirmed, already and not draft)
    if not ok:
        state.log(aid, "submit", f"Blocked by the safety check: {why}")
        return {"ok": False, "message": why}

    try:
        upload_ids = [lms.upload_file(name, data) for name, data in files]
        state.log(aid, "submit", f"Uploaded {len(upload_ids)} file(s) to iClass storage", {"upload_ids": upload_ids})
        result = lms.submit(aid, upload_ids, comment=comment, draft=draft)
    except LMSError as e:
        state.log(aid, "error", f"Submitting failed: {e}")
        return {"ok": False, "message": str(e)}

    sub = (result or {}).get("submission", result) or {}
    receipt = {"submission_id": sub.get("id"), "submitted_at": sub.get("submitted_at") or sub.get("created_at"),
               "draft": draft, "files": [n for n, _ in files], "by": "agent"}
    if draft:
        state.add_submission(aid, "draft", receipt["files"], "", receipt=receipt)
        state.log(aid, "submit", "Saved as a DRAFT in iClass (not handed in)", receipt)
        return {"ok": True, "message": "Saved as a draft in iClass. It is not handed in yet.", "receipt": receipt}

    # Read back from iClass and check what it really has
    in_iclass = latest_submission(lms, aid)
    names_back = sorted(u.get("name") for u in (in_iclass or {}).get("uploads", []))
    receipt["confirmed"] = bool(in_iclass) and names_back == sorted(receipt["files"])
    state.upsert(aid, status="submitted", receipt=receipt)
    state.add_submission(aid, "submitted", receipt["files"], "", receipt=receipt)
    state.log(aid, "submit", f"Submitted to iClass; confirmed by reading it back: {receipt['confirmed']}", receipt)
    post = check_in_iclass(lms, aid, quiet=True)
    notify(aid, "Submitted", f"{a['title']} was handed in" + ("" if receipt["confirmed"] else
           " - but the read-back did not match, please check iClass"))
    return {"ok": True, "message": "Handed in.", "receipt": receipt, "post_report": post}


def check_in_iclass(lms, aid: int, quiet: bool = False) -> dict | None:
    """Download the latest submission from iClass and check it against the requirements."""
    a = state.get(aid)
    sub = latest_submission(lms, aid)
    if not sub:
        return None
    files = []
    for u in sub.get("uploads", []):
        try:
            files.append((u["name"], lms.download_upload(u["id"])))
        except LMSError as e:
            state.log(aid, "check", f"Could not download {u.get('name')}: {e}")
    report = checker.check_submission(a, files, already_submitted=False, skip_deadline=True)
    receipt = {"submission_id": sub.get("id"), "submitted_at": sub.get("submitted_at"), "confirmed": True,
               "files": [u.get("name") for u in sub.get("uploads", [])]}
    state.add_submission(aid, "iclass", receipt["files"], report["sha256"], report=report, receipt=receipt)
    state.upsert(aid, status="submitted", receipt=(a.get("receipt") or {}) | receipt)
    state.log(aid, "check", f"Checked the submission in iClass: {report['verdict']} "
              f"({report['fails']} problems, {report['warns']} to review)")
    if not quiet and report["verdict"] == "problems":
        notify(aid, "Check your submission", f"{a['title']}: {report['fails']} requirement(s) may be missing.")
    return report
