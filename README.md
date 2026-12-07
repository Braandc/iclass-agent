# Assignment Monitoring & Submission Agent (TKU iClass)

An autonomous agent that monitors TKU iClass (TronClass), detects new assignments, interprets their
requirements, plans the work, prepares an outline (it is strictly **assist only** and never writes your final work), verifies the result, and lets the
student check and submit their work through it, verifying it against the requirements before and after submitting.

## Setup (once)

```bash
cd ~/Documents/assignment-agent
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```
`.env` must contain:
```
GEMINI_API_KEY=...
ICLASS_USERNAME=...      # TKU student ID
ICLASS_PASSWORD=...
```
These are only read from `.env`, never logged. If the automated login ever breaks, log in in the browser and set
`ICLASS_SESSION=` to the `session` cookie of iclass.tku.edu.tw instead.

## Run (2 terminal tabs)

```bash
# Tab 1 - the agent: polls iClass every 5 minutes (Ctrl+C to stop). --once does a single pass.
.venv/bin/python run_agent.py

# Tab 2 - the dashboard (opens in the browser)
.venv/bin/streamlit run dashboard.py
```

The agent is **strictly assist only**: it gives outlines, ideas and checklists, never full drafts, and this can't be
changed in the settings. If an instructor forbids AI, it automatically does even less (checklist and schedule only).

## Using the dashboard

- **🏠 Home:** what's due this week, what's ready for you, and a "Next up" card. Click **Open** on any assignment.
- **📝 Assignment:**
  1. **What's required:** a plain-language checklist, plus questions to ask your instructor.
  2. **Agent's help:** the outline (or, if the instructor forbids AI, a checklist), with a Word download.
  3. **Check & submit:** drop the file you wrote, then **Check my work**, then **Submit to iClass** (or **Save as draft in iClass**). A confirmation box always appears first.
  4. **Submission:** the iClass receipt, the check of what iClass actually received, and the history.
- **📬 Submissions:** every check and submission.
- **⚙️ Settings:** iClass connection and "Check iClass now", how the agent helps (fixed: assist only) with a per-course
  overview, and reminder timing.

## What the agent does by itself

1. **Monitor:** finds new or changed homework in your current courses.
2. **Interpret:** Gemini reads the description and attachments (.docx/.pdf/.pptx) and extracts the requirements.
3. **Policy:** always assist only; if the instructor forbids AI, the stricter rule wins (checklist only).
4. **Plan and execute:** Gemini works through tools to produce an outline or brief.
5. **Verify:** checks its own output covers every required part and revises (up to 2 rounds).
6. **Watch submissions:** when you hand something in, even directly in iClass, the agent downloads it from iClass and **checks it against the requirements**. If something seems missing, you get a notification.
7. **Remind:** sends deadline reminders.

## Requirement checks (`agent/checker.py`)

- **Basic checks (code):** file attached and readable, file type matches the instructions, length, required parts present, deadline, resubmission allowed, and a group-submission warning.
- **Requirement review (Gemini):** each requirement is marked met, partial or missing, with a quote from your work and a suggested fix.
- In **No-AI courses** only the basic checks run, because sending your work to an AI would break the course rule.
- Audio, video and images can't be read. The agent says so instead of guessing.

## Safety

- **Only you submit.** Submitting happens in the dashboard, after **Check my work**, through a confirmation dialog with an "I have reviewed this" tick box. The agent loop never submits (`agent/submitter.py` is the only code that calls iClass's submit endpoint).
- `agent/policy.py` blocks a submission when:
  - you haven't confirmed it,
  - there's no file,
  - the deadline has passed,
  - it's a resubmission and resubmission is closed, or
  - it would submit the agent's own text (never allowed: the agent is assist only).
- Every function has a comment (or docstring) explaining what that group of code does.
- After submitting, the agent reads the submission back from iClass to confirm the files arrived.
- **Save as draft in iClass** uploads without handing in, which is useful for trying things out.

## Files

| Path | Role |
|---|---|
| `agent/iclass_auth.py` | Log in via TKU SSO → Keycloak → iClass |
| `agent/iclass_client.py` | Read courses, homework, attachments, submissions; upload and submit files |
| `iclass_probe.py` | Read-only script used to map the iClass API |
| `agent/monitor.py` | ① Detect new or changed homework |
| `agent/interpreter.py` | ② Instructions → structured spec (LLM) |
| `agent/planner.py` | ③ Urgency ordering + step plan |
| `agent/executor.py`, `agent/tools.py` | ④ Tool-calling loop |
| `agent/verifier.py` | ⑤ Rule checks on the outline/brief, revision feedback |
| `agent/policy.py` | ⑥ AI policy + submission gate (code only) |
| `agent/checker.py` | Checks the student's work against the requirements |
| `agent/submitter.py` | Check → upload → submit → read back → check again |
| `run_agent.py` | Main loop (monitor thread + worker), submission sync, deadline warnings |
| `agent/render.py` | Outline → .docx |
| `agent/state.py` | SQLite memory + audit log (`data/agent.db`) |
| `agent/llm.py` | Gemini client, cache, throttle |
| `dashboard.py` | Student UI |
| `config.json` | Warning hours, poll interval |
