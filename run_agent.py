"""The agent's main loop: monitor -> interpret -> plan -> execute -> verify -> gate -> notify.

  .venv/bin/python run_agent.py            # run forever, polling every poll_seconds
  .venv/bin/python run_agent.py --once     # one sweep, then exit
  .venv/bin/python run_agent.py --reset    # forget everything the agent knows, then run
"""

import argparse
import threading
import time
import traceback

from agent import executor, interpreter, monitor, planner, policy, state, submitter, verifier
from agent.config import load_config
from agent.lms_client import LMSError, make_client
from agent.notify import notify

WORK_STATUSES = ("detected", "interpreted", "planned", "drafted")  # unfinished pipeline work
OPEN_STATUSES = ("awaiting_approval", "approved", "brief_ready", "needs_review", "failed") + WORK_STATUSES


# The full pipeline for ONE assignment: interpret -> policy -> plan -> execute -> verify (revise) -> hand-off.
def process(lms, cfg: dict, aid: int) -> None:
    a = state.get(aid)

    # 2. Interpret
    texts = {}
    for name in a["detail"].get("attachments", []):
        try:
            texts[name] = lms.get_file(name)
        except LMSError as e:
            state.log(aid, "interpret", f"Could not read attachment {name}: {e}")
    spec = interpreter.interpret(a["detail"], texts)
    pol, why = policy.effective_policy(cfg, a["course_id"], spec["ai_policy_stated"])
    mode = policy.MODES[pol]
    state.upsert(aid, spec=spec, policy=pol, status="interpreted")
    state.log(aid, "interpret", f"{spec['deliverable_type']}, {spec['word_min']}-{spec['word_max']} words, "
              f"{len(spec['requirements'])} requirements; instructor AI policy: {spec['ai_policy_stated']}", spec)
    state.log(aid, "policy", f"Effective policy: {pol} -> mode '{mode}' ({why})")
    if spec["ambiguities"]:
        notify(aid, "Question for your instructor?", f"{a['title']}: " + "; ".join(spec["ambiguities"][:2]))

    # 3. Plan
    a = state.get(aid)
    p = planner.plan(a, mode)
    state.upsert(aid, plan=p, status="planned")
    state.log(aid, "plan", f"{len(p['steps'])} steps, start by {p['start_by']}, urgency {p['urgency']}", p)

    # 4. Execute + 5. Verify (with revision loop)
    a = state.get(aid)
    result = executor.run(lms, a, mode, max_steps=cfg.get("max_tool_steps", 8))
    state.upsert(aid, draft=result["draft"], status="drafted")
    state.log(aid, "execute", f"Draft produced in {result['steps_used']} model steps "
              f"({len(result['trace'])} tool calls)", result["trace"])
    check = verifier.verify(spec, result["draft"], mode)
    state.log(aid, "verify", "Passed" if check["passed"] else f"Problems: {len(check['feedback'])}", check)

    revisions = 0
    while not check["passed"] and revisions < cfg.get("max_revisions", 2):
        revisions += 1
        a = state.get(aid)
        result = executor.run(lms, a, mode, max_steps=cfg.get("max_tool_steps", 8), feedback=check["feedback"])
        state.upsert(aid, draft=result["draft"], revisions=revisions)
        state.log(aid, "execute", f"Revision {revisions}: {len(result['trace'])} tool calls", result["trace"])
        check = verifier.verify(spec, result["draft"], mode)
        state.log(aid, "verify", "Passed" if check["passed"] else f"Still {len(check['feedback'])} problems", check)
    state.upsert(aid, verify=check)

    # 6. Gate
    a = state.get(aid)
    if mode == "brief_only":
        state.upsert(aid, status="brief_ready")
        notify(aid, "Study brief ready", f"{a['title']} - AI not allowed, so the agent made a checklist only. "
               f"Due in {policy.hours_left(a['end_time']):.0f} h.")
        return
    decision, why = policy.submission_decision(cfg, a)
    state.log(aid, "gate", f"Decision: {decision} ({why})")
    if decision == "await_student":
        state.upsert(aid, status="awaiting_approval")
        what = "outline" if mode == "assist" else "draft"
        notify(aid, "Ready for you", f"{a['title']}: {what} ready. Due in {policy.hours_left(a['end_time']):.0f} h.")
    else:
        state.upsert(aid, status="needs_review")


def sync_student_submissions(lms) -> None:
    """Notice work the student handed in directly in iClass, and check it against the requirements."""
    for a in state.by_status("awaiting_approval", "brief_ready", "needs_review", "failed"):  # not mid-processing
        try:
            if submitter.latest_submission(lms, a["id"]):
                state.log(a["id"], "monitor", "Found a submission made directly in iClass - checking it")
                submitter.check_in_iclass(lms, a["id"])
        except LMSError:
            continue


# Send reminders before deadlines and mark missed ones.
def deadline_watch(cfg: dict) -> None:
    for a in state.by_status(*OPEN_STATUSES):
        left = policy.hours_left(a["end_time"])
        if left <= 0:
            state.upsert(a["id"], status="missed")
            notify(a["id"], "Deadline passed", f"{a['title']} was not submitted.")
        elif left <= cfg.get("escalate_hours", 24) and not a["escalated"]:
            state.upsert(a["id"], escalated=1)
            todo = {"awaiting_approval": "finish and submit it", "brief_ready": "do and submit your work",
                    "needs_review": "check what the agent flagged", "failed": "check the error"}.get(a["status"], "check it")
            notify(a["id"], "Deadline soon", f"{a['title']} is due in {left:.1f} h - please {todo}.")


def work_once(lms) -> bool:
    """Do ONE unit of work: the most urgent pending assignment.
    Returns True if something was done. Re-checking the queue after every item means an
    urgent assignment posted meanwhile jumps ahead (earliest deadline first)."""
    cfg = load_config()
    pending = state.by_status(*WORK_STATUSES)  # already sorted by deadline
    if not pending:
        return False
    a = pending[0]
    try:
        process(lms, cfg, a["id"])
    except Exception as e:  # one broken assignment must not stop the agent
        state.upsert(a["id"], status="failed")
        state.log(a["id"], "error", f"{type(e).__name__}: {e}", traceback.format_exc()[-1500:])
    return True


def sweep(lms) -> None:
    """One full pass (used by --once and the dashboard button): monitor, do all work, check deadlines."""
    monitor.poll(lms)
    while work_once(lms):
        pass
    sync_student_submissions(lms)
    deadline_watch(load_config())


def monitor_loop(lms, interval: float, stop: threading.Event) -> None:
    """Runs in its own thread so new assignments are noticed even while the worker is busy drafting.
    During a network outage only the first failure is logged, then one line when iClass is reachable again."""
    failures = 0  # consecutive polls that could not reach iClass
    while not stop.is_set():
        try:
            monitor.poll(lms)
            if failures:
                state.log(None, "agent", f"Reconnected to iClass after {failures} failed poll(s)")
                failures = 0
            sync_student_submissions(lms)
            deadline_watch(load_config())
        except LMSError as e:
            failures += 1
            if failures == 1:
                state.log(None, "error", f"{e} (will keep retrying quietly)")
        except Exception as e:
            state.log(None, "error", f"Monitor: {type(e).__name__}: {e}")
        stop.wait(interval)


# Command line entry: --reset, --once, or run forever (monitor thread + worker loop).
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--interval", type=float)
    args = ap.parse_args()
    if args.reset:
        state.reset()
    cfg = load_config()
    lms = make_client(cfg)
    state.log(None, "agent", "Connected to iClass")
    if args.once:
        try:
            sweep(lms)
        except LMSError as e:
            state.log(None, "error", str(e))
        return
    interval = args.interval or cfg.get("poll_seconds", 20)
    state.log(None, "agent", f"Agent started (monitor polls every {interval:.0f}s; worker runs in parallel)")
    stop = threading.Event()
    threading.Thread(target=monitor_loop, args=(lms, interval, stop), daemon=True).start()
    try:
        while True:
            if not work_once(lms):
                time.sleep(2)
    except KeyboardInterrupt:
        stop.set()
        state.log(None, "agent", "Agent stopped")


if __name__ == "__main__":
    main()
