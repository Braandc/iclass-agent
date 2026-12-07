"""Stage 2 - Interpret: turn the instructor's free-text instructions into a structured spec.

The deadline is NOT asked from the model: it comes from the LMS as structured
data, which is more reliable than having an LLM read it from text.
"""

import re

from agent import llm

PROMPT_VERSION = "interp-v2"
DELIVERABLE_TYPES = ["reflection", "essay", "paragraph", "outline", "case_response", "problem_set", "report", "other"]
POLICIES = ["allowed", "assist_only", "forbidden", "not_stated"]

SYSTEM = f"""You read university assignment instructions and extract the requirements as JSON for an assistant agent.
Only extract what the instructions and attachments actually say; do not invent requirements.

Return ONLY a JSON object with these keys:
{{
 "summary": one sentence describing the task,
 "deliverable_type": one of {DELIVERABLE_TYPES},
 "submit_format": "text" or "file",
 "word_min": integer or null,
 "word_max": integer or null,
 "required_sections": list of headings or parts that must appear (exact wording if headings are given),
 "requirements": list of short, checkable requirements (each one line),
 "rubric": list of {{"criterion": str, "points": number or null}} if a rubric is given, else [],
 "attachments_needed": list of attachment file names needed to do the task,
 "ai_policy_stated": one of {POLICIES} - what the instructions say about AI tools.
    "allowed" = AI may be used for the work (possibly with disclosure);
    "assist_only" = only brainstorming/feedback, the work itself must be the student's own;
    "forbidden" = no AI tools;  "not_stated" = not mentioned,
 "disclosure_required": true if AI use must be disclosed,
 "estimated_hours": realistic hours a student needs (number),
 "ambiguities": list of unclear or missing points the student should ask the instructor about ([] if none)
}}"""


# Convert the LLM's value to an int, or None if it isn't a number.
def _int_or_none(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def normalise(data: dict) -> dict:
    """Make sure the spec has the right shape whatever the model returned."""
    # Make sure a value is a list of strings.
    def as_list(x):
        return [str(i) for i in x] if isinstance(x, list) else ([str(x)] if x else [])

    rubric = []
    for r in data.get("rubric") or []:
        if isinstance(r, dict) and r.get("criterion"):
            rubric.append({"criterion": str(r["criterion"]), "points": r.get("points")})
    try:
        hours = float(data.get("estimated_hours") or 1)
    except (TypeError, ValueError):
        hours = 1.0
    spec = {
        "summary": str(data.get("summary", "")),
        "deliverable_type": data.get("deliverable_type") if data.get("deliverable_type") in DELIVERABLE_TYPES else "other",
        "submit_format": "file" if data.get("submit_format") == "file" else "text",
        "word_min": _int_or_none(data.get("word_min")),
        "word_max": _int_or_none(data.get("word_max")),
        "required_sections": as_list(data.get("required_sections")),
        "requirements": as_list(data.get("requirements")),
        "rubric": rubric,
        "attachments_needed": as_list(data.get("attachments_needed")),
        "ai_policy_stated": data.get("ai_policy_stated") if data.get("ai_policy_stated") in POLICIES else "not_stated",
        "disclosure_required": bool(data.get("disclosure_required", False)),
        "estimated_hours": max(0.25, min(40.0, hours)),
        "ambiguities": as_list(data.get("ambiguities")),
    }
    if spec["word_min"] and spec["word_max"] and spec["word_min"] > spec["word_max"]:
        spec["word_min"], spec["word_max"] = spec["word_max"], spec["word_min"]
    return spec


def interpret_offline(detail: dict, attachment_texts: dict) -> dict:
    """Rule-based fallback used when no LLM is available."""
    d = detail["description"]
    low = d.lower()
    m = re.search(r"(\d+)\s*[-–to]+\s*(\d+)\s*words?", d)
    heads = re.search(r"headings?:?\s*(.+?)\.", d, re.I)
    if "not permitted" in low or "no ai" in low or "not allowed" in low:
        policy = "forbidden"
    elif "brainstorming" in low or "own writing" in low or "own words" in low:
        policy = "assist_only"
    elif "ai" in low and ("permitted" in low or "allowed" in low):
        policy = "allowed"
    else:
        policy = "not_stated"
    return normalise({
        "summary": detail["title"],
        "deliverable_type": next((t for t in DELIVERABLE_TYPES if t.split("_")[0] in low), "other"),
        "submit_format": detail.get("submit_type", "text"),
        "word_min": m.group(1) if m else None,
        "word_max": m.group(2) if m else None,
        "required_sections": [h.strip() for h in re.split(r",|\band\b", heads.group(1))] if heads else [],
        "requirements": [s.strip() for s in re.split(r"(?<=\.)\s+", d) if s.strip()],
        "attachments_needed": detail.get("attachments", []),
        "ai_policy_stated": policy,
        "disclosure_required": "disclos" in low,
        "estimated_hours": 2,
        "ambiguities": [],
    })


# Stage 2: send the description + attachment texts to Gemini and get back a structured spec
# (requirements, word range, sections, rubric, AI policy, unclear points). Falls back to rules if offline.
def interpret(detail: dict, attachment_texts: dict) -> dict:
    if llm.offline():
        return interpret_offline(detail, attachment_texts)
    att = "\n\n".join(f"--- ATTACHMENT {name} ---\n{text[:4000]}" for name, text in attachment_texts.items())
    user = (f"[{PROMPT_VERSION}]\nTITLE: {detail['title']}\nSUBMISSION TYPE IN LMS: {detail.get('submit_type', 'text')}\n\n"
            f"INSTRUCTIONS:\n{detail['description']}\n\n{att or '(no attachments)'}")
    return normalise(llm.chat_json(SYSTEM, user, temperature=0.0))
