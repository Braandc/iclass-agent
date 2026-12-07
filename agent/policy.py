"""Stage 6 - Policy gate: decide what the agent is ALLOWED to do for each assignment.

The agent is strictly ASSIST ONLY. It never writes the student's final work.

  assist_only  -> the agent gives an outline, ideas and feedback; the student writes the final text
  forbidden    -> used when the instructor forbids AI: the agent only summarises the task and sends reminders

There is no "full draft" mode and no per-course setting that can turn one on.
Submitting is never a tool the LLM can call. Only this deterministic code decides, and only
after the student has confirmed in the dashboard.
"""

from datetime import datetime, timezone

MODES = {"assist_only": "assist", "forbidden": "brief_only"}


def effective_policy(cfg: dict, course_id: int, stated: str) -> tuple[str, str]:
    """Returns (policy, reason). Always assist_only, unless the instructor forbids AI (stricter wins)."""
    if stated == "forbidden":
        return "forbidden", "the instructor's instructions forbid AI, so the agent only makes a checklist"
    return "assist_only", "the agent is assist-only: it helps you prepare, you write the work"


# Hours until a deadline (infinity if there is none).
def hours_left(end_time: str | None) -> float:
    if not end_time:
        return float("inf")  # no deadline set
    return (datetime.fromisoformat(end_time) - datetime.now(timezone.utc)).total_seconds() / 3600


def submission_decision(cfg: dict, a: dict) -> tuple[str, str]:
    """After preparing and verifying. The agent never submits by itself: the student does,
    from the dashboard. Returns 'await_student' or 'never' (deadline passed)."""
    if hours_left(a["end_time"]) <= 0:
        return "never", "deadline has passed"
    if a["policy"] == "forbidden":
        return "await_student", "AI is forbidden: the student does the work and can submit it through the agent"
    return "await_student", "assist-only: the student writes the work, the agent checks it and submits only when confirmed"


# The last safety gate before anything is sent to iClass. Every rule here is plain code, not AI.
def can_submit_now(a: dict, files: list[str], uses_agent_draft: bool, confirmed: bool,
                   already_submitted: bool = False) -> tuple[bool, str]:
    """Final safety check right before anything is sent to iClass."""
    if not confirmed:
        return False, "the student has not confirmed this submission"
    if uses_agent_draft:
        return False, "the agent is assist-only: its own text can never be submitted"
    if not files:
        return False, "no file to submit"
    if hours_left(a["end_time"]) <= 0:
        return False, "the deadline has passed"
    if already_submitted and not a["detail"].get("is_resubmit_open"):
        return False, "already submitted and resubmission is closed"
    return True, "ok"
