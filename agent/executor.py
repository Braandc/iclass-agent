"""Stage 4 - Execute: a tool-calling loop (ReAct style) where the LLM does the work.

The model decides which tool to call next (read an attachment, save a draft,
run the checks...), sees the result, and continues until it calls `finish`
or runs out of steps.
"""

import json

from agent import llm
from agent.tools import TOOL_SPECS, Toolbox

PROMPT_VERSION = "exec-v3"

MODE_RULES = {
    "assist": ("Do NOT write the deliverable itself. Save an OUTLINE only: for each required part give 2-3 bullet-point "
               "ideas or questions to think about, plus a short self-check list based on the rubric. No full sentences "
               "that could be pasted in as the answer."),
    "brief_only": ("AI tools are forbidden for this work. Do NOT solve, answer or hint at any solution. Save a short study "
                   "brief with: '## What is asked', '## Checklist' (what to hand in, format, deadline) and "
                   "'## Suggested schedule'. Nothing else."),
}

SYSTEM = """You are an assignment assistant agent working for one university student.
You work ONLY through the tools. Typical order: read the attachments you need, save_draft, check_requirements,
fix and save again if something fails, then finish. You cannot submit anything - the student's approval step does that.
Never invent quotes or sources that are not in the course files."""


# Template outline/brief used when no LLM is available, so the pipeline still works offline.
def _offline_draft(a: dict, mode: str) -> str:
    spec = a["spec"]
    if mode == "brief_only":
        return (f"## What is asked\n{spec['summary']}\n\n## Checklist\n" +
                "\n".join(f"- [ ] {r}" for r in spec["requirements"]) +
                f"\n- [ ] Submit before {a['end_time']}\n\n## Suggested schedule\n- Start at least 2 days before the deadline")
    secs = spec["required_sections"] or ["Main points"]
    return "\n\n".join(f"## {s}\n- Idea: ...\n- Question to think about: ..." for s in secs)


# The ReAct tool loop: give Gemini the task, let it pick a tool, run that tool, send back the result,
# and repeat until it calls 'finish' or runs out of steps. Returns the outline/brief and a trace of every step.
def run(lms, a: dict, mode: str, max_steps: int = 8, feedback: list[str] | None = None) -> dict:
    """Returns {"draft", "summary", "trace", "steps_used"}."""
    box = Toolbox(lms, a, mode, draft=a.get("draft") or "")
    if llm.offline():
        box.call("save_draft", {"content": _offline_draft(a, mode)})
        box.call("check_requirements", {})
        box.call("finish", {"summary": "offline template"})
        return {"draft": box.draft, "summary": box.summary, "trace": box.trace, "steps_used": 3}

    spec, plan = a["spec"], a.get("plan") or {}
    task = (f"[{PROMPT_VERSION}]\nASSIGNMENT: {a['title']} ({a['course_name']})\nDEADLINE (UTC): {a['end_time']}\n"
            f"INSTRUCTIONS:\n{a['detail']['description']}\n\nATTACHMENTS: {a['detail'].get('attachments', [])}\n"
            f"EXTRACTED SPEC: {json.dumps(spec, ensure_ascii=False)}\n\nMODE: {mode}\n{MODE_RULES[mode]}\n\n"
            f"PLAN:\n" + "\n".join(f"{i + 1}. {s['step']}" for i, s in enumerate(plan.get("steps", []))))
    if feedback:
        task += ("\n\nREVISION REQUEST - the verifier found these problems with the current draft. "
                 "Fix them and save the whole improved draft:\n" + "\n".join(f"- {f}" for f in feedback) +
                 f"\n\nCURRENT DRAFT:\n{box.draft}")

    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}]
    nudged = False
    steps = 0
    for steps in range(1, max_steps + 1):
        out = llm.chat_tools(messages, TOOL_SPECS)
        if not out["tool_calls"]:
            if box.trace and box.trace[-1]["tool"] == "save_draft" or nudged:
                break  # answered in text right after saving (or ignored the nudge): stop here
            nudged = True
            messages.append({"role": "assistant", "content": out["content"] or ""})
            messages.append({"role": "user", "content": "Use the tools: save the deliverable with save_draft, then call finish."})
            continue
        messages.append(out["raw"])
        for c in out["tool_calls"]:
            result = box.call(c["name"], c["arguments"])
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": result})
        if box.finished:
            break
    return {"draft": box.draft, "summary": box.summary, "trace": box.trace, "steps_used": steps}
