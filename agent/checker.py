"""Check the STUDENT'S work against the assignment requirements, before and after submitting.

Two layers, like the verifier for the agent's own drafts:
  1. deterministic checks (code): readable, allowed file type, length, required parts, deadline,
     resubmission, group submission
  2. requirement review (Gemini): each requirement / rubric item -> met / partial / missing, with a short
     quote from the work as evidence and a one-line fix

For courses where AI is FORBIDDEN, only layer 1 runs: sending the work to an AI for feedback would
itself break the instructor's rule.
"""

import hashlib
import re

from agent import llm
from agent.iclass_client import extract_text
from agent.policy import hours_left
from agent.verifier import word_count

PROMPT_VERSION = "check-v1"
MEDIA_EXT = (".mov", ".mp4", ".m4a", ".mp3", ".wav", ".jpg", ".jpeg", ".png", ".heic", ".gif", ".zip")
TYPE_WORDS = {  # words an instructor might use -> file extensions they accept
    "pdf": (".pdf",), "word": (".docx", ".doc"), "docx": (".docx", ".doc"),
    "ppt": (".pptx", ".ppt"), "pptx": (".pptx", ".ppt"), "powerpoint": (".pptx", ".ppt"),
    "slides": (".pptx", ".ppt", ".pdf"), "mp3": (".mp3",), "mp4": (".mp4", ".mov"), "video": (".mp4", ".mov"),
    "audio": (".mp3", ".m4a", ".wav"), "image": (".jpg", ".jpeg", ".png"), "photo": (".jpg", ".jpeg", ".png"),
}

SYSTEM = """You are a careful teaching assistant. A student is about to hand in (or has handed in) their own work.
Check it against EACH requirement. Be fair: give "met" when the work clearly does it, "partial" when it is
there but weak or incomplete, "missing" when you cannot find it. Do not rewrite the work.
Return ONLY JSON: {"items": [{"requirement": str, "verdict": "met"|"partial"|"missing",
 "evidence": short quote or description from the work (max 20 words, "" if missing),
 "fix": one short, concrete suggestion ("" if met)}],
 "overall": one or two encouraging sentences on what to do before submitting}"""


# Find which file types the instructions ask for (e.g. 'PDF', 'PowerPoint') so we can compare them with the upload.
def requested_types(description: str) -> set[str]:
    low = description.lower()
    exts = set()
    for word, e in TYPE_WORDS.items():
        if re.search(rf"\b{word}\b", low):
            exts.update(e)
    return exts


# Small helper: build one check result row {check, status pass/warn/fail, detail}.
def _check(name, status, detail=""):
    return {"check": name, "status": status, "detail": detail}


# Main checker. Reads the student's files, runs the code checks (file present, readable, type, length,
# required parts, deadline, resubmission, group), then - unless AI is forbidden - asks Gemini whether each
# requirement is met, partly met or missing. Combines everything into one report with a verdict.
def check_submission(a: dict, files: list[tuple[str, bytes]], already_submitted: bool = False,
                     use_ai: bool | None = None, skip_deadline: bool = False) -> dict:
    """a = assignment row from agent/state.py (needs detail, spec, policy, end_time)."""
    spec, detail = a.get("spec") or {}, a["detail"]
    use_ai = (a.get("policy") != "forbidden") if use_ai is None else use_ai
    checks = []
    texts, names = [], []
    digest = hashlib.sha256()

    if not files:
        checks.append(_check("A file is attached", "fail", "no file selected"))
    for name, data in files:
        names.append(name)
        digest.update(name.encode() + data)
        low = name.lower()
        if not data:
            checks.append(_check(f"{name} is not empty", "fail", "the file is empty"))
            continue
        if low.endswith(MEDIA_EXT):
            checks.append(_check(f"{name} content", "warn",
                                 "audio/video/image: the agent can't read this - check the content yourself"))
            continue
        text = extract_text(name, data)
        if text.startswith("[") and text.endswith("]"):
            checks.append(_check(f"{name} is readable", "warn", text.strip("[]")))
        elif len(text.split()) < 5:
            checks.append(_check(f"{name} has text", "warn", "almost no text found (scanned or image-only?)"))
        else:
            checks.append(_check(f"{name} is readable", "pass", f"{len(text.split())} words found"))
            texts.append(f"=== {name} ===\n{text}")

    # file type
    wanted = requested_types(detail.get("description", ""))
    if wanted and files:
        bad = [n for n in names if not n.lower().endswith(tuple(wanted))]
        status = "fail" if len(bad) == len(names) else ("warn" if bad else "pass")
        tdetail = f"instructions mention {', '.join(sorted(wanted))}"
        if status == "fail":
            tdetail += f"; none of your files is one of these ({', '.join(bad)})"
        elif bad:
            tdetail += f"; extra file(s) of another type: {', '.join(bad)}"
        checks.append(_check("File type matches the instructions", status, tdetail))

    full_text = "\n\n".join(texts)
    # length
    lo, hi = spec.get("word_min"), spec.get("word_max")
    if (lo or hi) and full_text:
        n = word_count(full_text)
        ok = (lo is None or n >= lo) and (hi is None or n <= hi)
        near = (lo is None or n >= lo * 0.9) and (hi is None or n <= hi * 1.1)
        checks.append(_check("Length", "pass" if ok else ("warn" if near else "fail"),
                             f"about {n} words (required {lo or 0}-{hi or 'any'})"))
    # required parts (exact wording; the AI review judges looser matches)
    for sec in spec.get("required_sections", []):
        if full_text:
            found = sec.lower() in full_text.lower()
            checks.append(_check(f"Includes: {sec}", "pass" if found else "warn",
                                 "" if found else "exact wording not found - see the requirement review"))
    # deadline / resubmission / group
    left = hours_left(a["end_time"])
    if skip_deadline:
        pass  # checking work that is already handed in
    elif left <= 0:
        checks.append(_check("Before the deadline", "fail", "the deadline has passed"))
    else:
        checks.append(_check("Before the deadline", "pass" if left > 2 else "warn", f"{left:.1f} h left"))
    if already_submitted:
        if detail.get("is_resubmit_open"):
            checks.append(_check("Resubmission", "warn", "this will replace your earlier submission"))
        else:
            checks.append(_check("Resubmission", "fail", "you already submitted and resubmission is closed"))
    if detail.get("submit_by_group"):
        checks.append(_check("Group submission", "warn", "this submits for your whole group"))

    # requirement review
    items, overall, note = [], "", ""
    reqs = [r["criterion"] for r in spec.get("rubric", [])] or spec.get("requirements", [])
    if not use_ai:
        note = "AI is not allowed in this course, so only the basic checks were run (no AI review of your work)."
    elif not full_text:
        note = "No readable text, so the requirements could not be reviewed automatically."
    elif not reqs:
        note = "No specific requirements were found in the instructions."
    elif llm.offline():
        note = "AI review unavailable (offline mode)."
    else:
        words = full_text.split()
        user = (f"[{PROMPT_VERSION}]\nASSIGNMENT: {a['title']}\nINSTRUCTIONS:\n{detail.get('description', '')}\n\n"
                f"REQUIREMENTS:\n" + "\n".join(f"- {r}" for r in reqs) +
                f"\n\nSTUDENT'S WORK ({min(len(words), 6000)} of {len(words)} words):\n" + " ".join(words[:6000]))
        try:
            data = llm.chat_json(SYSTEM, user, temperature=0.0)
            items = [i for i in data.get("items", []) if isinstance(i, dict)
                     and i.get("verdict") in ("met", "partial", "missing")]
            overall = str(data.get("overall", ""))
        except llm.LLMError as e:
            note = f"AI review failed: {e}"

    fails = sum(c["status"] == "fail" for c in checks) + sum(i["verdict"] == "missing" for i in items)
    warns = sum(c["status"] == "warn" for c in checks) + sum(i["verdict"] == "partial" for i in items)
    verdict = "problems" if fails else ("review" if warns else "ready")
    return {"files": names, "sha256": digest.hexdigest()[:16], "checks": checks, "requirements": items,
            "overall": overall, "note": note, "ai_review": bool(items), "fails": fails, "warns": warns,
            "verdict": verdict}
