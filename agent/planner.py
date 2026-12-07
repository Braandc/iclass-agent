"""Stage 3 - Plan: decide WHEN to work on each assignment and WHAT steps to take."""

from datetime import datetime, timedelta, timezone

from agent import llm
from agent.policy import hours_left

PROMPT_VERSION = "plan-v1"

MODE_GOALS = {
    "assist": "produce ONLY an outline, idea list and self-check questions; the student will write the final text themselves",
    "brief_only": "produce ONLY a short study brief (what is asked, checklist, suggested schedule); no answers or solutions",
}

SYSTEM = """You plan the work for an assistant agent helping a university student with one assignment.
The agent's tools: read_attachment, search_course_files, save_draft, check_requirements, finish.
Return ONLY JSON: {"steps": [{"step": short instruction, "tool": tool name or "think"}], "risks": [short strings]}
Use 3-7 steps. Respect the MODE strictly."""


def urgency(a: dict) -> float:
    """Higher = do first. Estimated work divided by the time left."""
    est = (a.get("spec") or {}).get("estimated_hours", 1)
    left = max(hours_left(a["end_time"]), 0.1)
    return est / left


# Sort assignments most urgent first.
def prioritise(assignments: list[dict]) -> list[dict]:
    return sorted(assignments, key=urgency, reverse=True)


# Stage 3: compute a 'start by' time and ask Gemini for 3-7 steps that respect the mode (outline or brief).
def plan(a: dict, mode: str) -> dict:
    spec = a["spec"]
    end = datetime.fromisoformat(a["end_time"])
    # Start early enough to leave the student review time: twice the estimate plus 12 h, never in the past.
    start_by = max(end - timedelta(hours=spec["estimated_hours"] * 2 + 12), datetime.now(timezone.utc))
    base = {"mode": mode, "goal": MODE_GOALS[mode], "start_by": start_by.isoformat(timespec="minutes"),
            "urgency": round(urgency(a), 3)}

    if llm.offline():
        steps = [{"step": f"Read {f}", "tool": "read_attachment"} for f in spec["attachments_needed"]]
        steps += [{"step": "Write the deliverable for this mode", "tool": "save_draft"},
                  {"step": "Check it against the requirements", "tool": "check_requirements"},
                  {"step": "Finish", "tool": "finish"}]
        return base | {"steps": steps, "risks": []}

    user = (f"[{PROMPT_VERSION}]\nMODE: {mode} - {MODE_GOALS[mode]}\nTITLE: {a['title']}\n"
            f"HOURS LEFT: {hours_left(a['end_time']):.1f}\nSPEC: {spec}")
    data = llm.chat_json(SYSTEM, user)
    steps = [s for s in data.get("steps", []) if isinstance(s, dict) and s.get("step")][:7]
    return base | {"steps": steps, "risks": [str(r) for r in data.get("risks", [])][:4]}
