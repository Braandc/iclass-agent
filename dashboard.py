"""Student dashboard for the Assignment Agent.

  .venv/bin/streamlit run dashboard.py

Pages: Home · Assignment · Submissions · Settings
The agent is strictly assist-only: it never writes your final work and never submits without your confirmation.
Submitting always happens here, by the student: Check my work -> Submit -> confirm in a dialog.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from agent import state, submitter
from agent.config import load_config, save_config
from agent.lms_client import LMSError, make_client
from agent.policy import hours_left
from agent.render import to_docx

st.set_page_config(page_title="Assignment Agent", page_icon="📚", layout="wide")
# Settings shared by every page: time zone, policy labels, statuses that mean 'agent still working'.
TZ = ZoneInfo("Asia/Taipei")
POLICY = {
    "assist_only": ("Assist only", "blue", "The agent gives an outline and checks your work; you write it."),
    "forbidden": ("No AI", "red", "The agent only makes a checklist and runs basic checks on your file."),
}
WORKING = ("detected", "interpreted", "planned", "drafted")

# A little CSS to tidy spacing and font sizes.
st.markdown("""
<style>
  .block-container {padding-top: 2rem; max-width: 1200px;}
  .small {color: var(--text-color); opacity: .65; font-size: .85rem;}
  .big-title {font-size: 1.15rem; font-weight: 600; margin: 0;}
  div[data-testid="stMetricValue"] {font-size: 1.8rem;}
</style>""", unsafe_allow_html=True)


# ---- helpers ------------------------------------------------------------------------------
# One iClass connection shared by every page (st.cache_resource keeps it between reruns).
@st.cache_resource(show_spinner="Connecting to iClass…")
def client():
    return make_client()


# Show a time in Taipei time.
def local(ts: str | None) -> str:
    if not ts:
        return "-"
    return datetime.fromisoformat(ts).astimezone(TZ).strftime("%a %d %b, %H:%M")


# Coloured countdown label for a deadline.
def due_badge(end_time: str) -> tuple[str, str]:
    h = hours_left(end_time)
    if h <= 0:
        return "Deadline passed", "gray"
    text = f"{h:.0f} h left" if h < 48 else f"{h / 24:.0f} days left"
    return text, ("red" if h < 24 else "orange" if h < 72 else "green")


# Latest check report for an assignment.
def last_check(aid: int) -> dict | None:
    for s in state.submissions(aid):
        if s["report"] and s["stage"] in ("iclass", "precheck"):
            return s
    return None


# Plain-language status label for an assignment card.
def status_badge(a: dict) -> tuple[str, str]:
    mode = (a.get("plan") or {}).get("mode")
    s = a["status"]
    if s in WORKING:
        return "🤖 Agent working", "gray"
    if s == "submitted":
        chk = next((x for x in state.submissions(a["id"]) if x["stage"] == "iclass" and x["report"]), None)
        if chk and chk["report"]["verdict"] == "problems":
            return "⚠️ Submitted · check issues", "orange"
        return "✅ Submitted", "green"
    if s == "awaiting_approval":
        return ("🧩 Outline ready", "blue")
    if s == "brief_ready":
        return "📋 Your turn", "orange"
    if s == "missed":
        return "🚫 Missed", "red"
    return "⚠️ Needs a look", "red"


# Jump to the Assignment page for one assignment.
def open_assignment(aid: int):
    st.session_state["aid"] = aid
    st.switch_page(PAGES["assignment"])


# Display a check report: verdict, each requirement (met/partial/missing) and the basic checks.
def show_report(report: dict, title: str = "Check result", submitted: bool = False):
    v = report["verdict"]
    msg = {"ready": "Looks complete - every check passed.",
           "review": f"{report['warns']} thing(s) worth a look.",
           "problems": (f"{report['fails']} requirement(s) may not be met - you can resubmit if iClass allows it."
                        if submitted else f"{report['fails']} problem(s) to fix before submitting.")}[v]
    {"ready": st.success, "review": st.warning, "problems": st.error}[v](f"**{title}:** {msg}")
    if report.get("overall"):
        st.markdown(f"💬 {report['overall']}")
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Basic checks**")
        for c in report["checks"]:
            icon = {"pass": "✅", "warn": "⚠️", "fail": "❌"}[c["status"]]
            st.markdown(f"{icon} {c['check']}" + (f"  \n<span class='small'>{c['detail']}</span>" if c["detail"] else ""),
                        unsafe_allow_html=True)
    with c2:
        st.markdown("**Requirements**")
        if report["requirements"]:
            for i in report["requirements"]:
                icon = {"met": "✅", "partial": "⚠️", "missing": "❌"}[i["verdict"]]
                with st.expander(f"{icon} {i['requirement']}", expanded=i["verdict"] != "met"):
                    if i.get("evidence"):
                        st.markdown(f"<span class='small'>Found: “{i['evidence']}”</span>", unsafe_allow_html=True)
                    if i.get("fix"):
                        st.markdown(f"👉 {i['fix']}")
                    if i["verdict"] == "met" and not i.get("evidence"):
                        st.caption("Looks fine.")
        else:
            st.caption(report.get("note") or "No requirement review.")


# ---- pages --------------------------------------------------------------------------------
# Home page: metrics, 'Next up' card, and assignment cards grouped by due date.
def page_home():
    rows = state.all_assignments()
    st.title("📚 Your assignments")
    st.caption("The agent watches iClass for you, explains what each assignment needs, helps you prepare it, "
               "and checks your work before and after you submit.")
    if not rows:
        st.info("Nothing yet. Make sure the agent is running: `.venv/bin/python run_agent.py`")
        return

    open_rows = [a for a in rows if a["status"] not in ("submitted", "missed")]
    week = [a for a in open_rows if hours_left(a["end_time"]) <= 24 * 7]
    later = [a for a in open_rows if hours_left(a["end_time"]) > 24 * 7]
    done = [a for a in rows if a["status"] in ("submitted", "missed")]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Due this week", len(week))
    c2.metric("Ready for you", sum(a["status"] in ("awaiting_approval", "brief_ready") for a in open_rows))
    c3.metric("Agent working", sum(a["status"] in WORKING for a in rows))
    c4.metric("Submitted", sum(a["status"] == "submitted" for a in rows))

    if open_rows:
        nxt = min(open_rows, key=lambda a: a["end_time"])
        with st.container(border=True):
            st.markdown("##### ⏭️ Next up")
            l, r = st.columns([4, 1], vertical_alignment="center")
            l.markdown(f"<p class='big-title'>{nxt['title']}</p><span class='small'>{nxt['course_name']} · due "
                       f"{local(nxt['end_time'])}</span>", unsafe_allow_html=True)
            txt, col = due_badge(nxt["end_time"])
            l.badge(txt, color=col)
            if r.button("Start →", type="primary", key="next", width="stretch"):
                open_assignment(nxt["id"])

    # One card per assignment with its status and an Open button.
    def cards(items, key):
        for a in items:
            with st.container(border=True):
                l, m, r = st.columns([5, 3, 1.2], vertical_alignment="center")
                l.markdown(f"<p class='big-title'>{a['title']}</p><span class='small'>{a['course_name']}</span>",
                           unsafe_allow_html=True)
                txt, col = due_badge(a["end_time"])
                stxt, scol = status_badge(a)
                with m:
                    st.badge(stxt, color=scol)
                    st.markdown(f"<span class='small'>Due {local(a['end_time'])} · {txt}</span>", unsafe_allow_html=True)
                if r.button("Open", key=f"{key}{a['id']}", width="stretch"):
                    open_assignment(a["id"])

    st.subheader(f"⏰ Due this week ({len(week)})")
    if week:
        cards(week, "w")
    else:
        st.caption("Nothing due in the next 7 days. 🎉")
    st.subheader(f"📅 Later ({len(later)})")
    if later:
        cards(later, "l")
    else:
        st.caption("Nothing else coming up.")
    with st.expander(f"✅ Done ({len(done)})"):
        cards(done, "d")


# Assignment page with four tabs: requirements, agent's help, check & submit, submission result.
def page_assignment():
    rows = state.all_assignments()
    if not rows:
        st.info("No assignments yet.")
        return
    ids = [a["id"] for a in rows]
    cur = st.session_state.get("aid", ids[0])
    aid = st.selectbox("Assignment", ids, index=ids.index(cur) if cur in ids else 0,
                       format_func=lambda i: next(f"{a['title']}  ·  {a['course_name']}" for a in rows if a["id"] == i),
                       label_visibility="collapsed")
    st.session_state["aid"] = aid
    a = state.get(aid)
    spec, plan = a.get("spec") or {}, a.get("plan") or {}
    mode = plan.get("mode")

    st.title(a["title"])
    txt, col = due_badge(a["end_time"])
    stxt, scol = status_badge(a)
    b = st.columns([1.3, 1.3, 1.3, 3])
    b[0].badge(txt, color=col)
    b[1].badge(stxt, color=scol)
    if a.get("policy"):
        label, pcol, _ = POLICY[a["policy"]]
        b[2].badge(label, color=pcol)
    st.markdown(f"<span class='small'>{a['course_name']} · due {local(a['end_time'])} (Taipei time)</span>",
                unsafe_allow_html=True)
    st.link_button("Open in iClass ↗", f"https://iclass.tku.edu.tw/course/{a['course_id']}/learning-activity#/{aid}")

    if a["status"] in WORKING:
        st.info("🤖 The agent is still reading and preparing this assignment. Check back in a minute.")

    t1, t2, t3, t4 = st.tabs(["① What's required", "② Agent's help", "③ Check & submit", "④ Submission"])

    # Tab 1: the requirements as a checklist, plus questions for the instructor.
    with t1:
        if spec:
            st.markdown(f"#### {spec['summary']}")
            info = []
            if spec.get("word_min") or spec.get("word_max"):
                info.append(f"📏 {spec.get('word_min') or 0}-{spec.get('word_max') or 'any'} words")
            info.append(f"📎 Hand in as: {'a file' if spec['submit_format'] == 'file' else 'text'}")
            info.append(f"⏱️ About {spec['estimated_hours']:g} h of work")
            if a["detail"].get("submit_by_group"):
                info.append("👥 Group submission")
            st.markdown(" · ".join(info))
            st.markdown("**Checklist**")
            for r in spec["requirements"]:
                st.checkbox(r, key=f"req{aid}{r}")
            if spec.get("required_sections"):
                st.markdown("**Must include:** " + ", ".join(spec["required_sections"]))
            if spec.get("ambiguities"):
                st.warning("**Unclear - consider asking your instructor:**\n" +
                           "\n".join(f"- {q}" for q in spec["ambiguities"]))
        with st.expander("Original instructions from iClass", expanded=not spec):
            st.write(a["detail"]["description"])
            if a["detail"].get("attachments"):
                st.caption("Attachments: " + ", ".join(a["detail"]["attachments"]))

    # Tab 2: the agent's outline (or checklist) with a Word download.
    with t2:
        if a.get("policy"):
            st.caption(f"**{POLICY[a['policy']][0]}** - {POLICY[a['policy']][2]}")
        if not a.get("draft"):
            st.caption("Nothing yet.")
        else:
            with st.container(border=True):
                st.markdown(a["draft"])
            st.download_button("⬇️ Download as Word (.docx)", to_docx(a["draft"]), file_name=f"{a['title'][:60]} - outline.docx",
                               mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        if plan.get("steps"):
            with st.expander("The agent's plan"):
                st.markdown("\n".join(f"{i + 1}. {s['step']}" for i, s in enumerate(plan["steps"])))
                st.caption(f"Suggested start: {local(plan.get('start_by'))}")
        if a["status"] not in ("submitted", "missed") and st.button("🔁 Prepare this again",
                                                                     help="Makes the agent read the assignment again and prepare a new outline"):
            state.upsert(aid, status="detected", revisions=0, draft=None, final_text=None)
            state.log(aid, "student", "Student asked the agent to redo this assignment")
            st.toast("The agent will redo this in a moment.")
            st.rerun()

    # Tab 3: upload your own file, 'Check my work', then submit or save as draft (always via the confirm pop-up).
    with t3:
        if hours_left(a["end_time"]) <= 0:
            st.error("The deadline has passed. iClass will not accept a normal submission.")
        st.caption("Upload the work **you** wrote. The agent checks it against the requirements; "
                   "nothing is sent to iClass until you confirm.")
        ups = st.file_uploader("Drop your file(s) here", accept_multiple_files=True, key=f"up{aid}")
        files = [(u.name, u.getvalue()) for u in ups or []]

        key = f"report{aid}"
        sig = tuple((n, len(d)) for n, d in files)
        if st.button("🔍 Check my work", type="primary", disabled=not files):
            with st.spinner("Checking against the requirements…"):
                st.session_state[key] = (sig, submitter.precheck(client(), aid, files))
        checked = st.session_state.get(key)
        if checked and checked[0] == sig:
            show_report(checked[1], "Before submitting")
            report = checked[1]
        else:
            report = None
            if files:
                st.caption("Run **Check my work** first - it takes a few seconds and catches missing parts.")

        if files:
            st.divider()
            c1, c2 = st.columns([1, 1])
            if c1.button("📤 Submit to iClass…", type="primary", width="stretch", disabled=report is None):
                confirm_dialog(aid, files, report, draft=False)
            if c2.button("💾 Save as draft in iClass…", width="stretch", disabled=report is None,
                         help="Uploads the file as a draft. It is NOT handed in."):
                confirm_dialog(aid, files, report, draft=True)

    # Tab 4: iClass receipt, the check of what iClass received, and the history.
    with t4:
        r = a.get("receipt")
        if r:
            st.success(f"Handed in {local(r.get('submitted_at'))} · files: {', '.join(r.get('files') or [])}"
                       + (" · confirmed in iClass ✓" if r.get("confirmed") else ""))
        else:
            st.caption("Not submitted yet.")
        chk = next((x for x in state.submissions(aid) if x["stage"] == "iclass" and x["report"]), None)
        if chk:
            show_report(chk["report"], "What's in iClass now", submitted=True)
            if st.button("🔄 Re-check what's in iClass"):
                with st.spinner("Downloading and checking…"):
                    submitter.check_in_iclass(client(), aid, quiet=True)
                st.rerun()
        elif r or a["status"] == "submitted":
            if st.button("🔍 Check what's in iClass"):
                with st.spinner("Downloading and checking…"):
                    submitter.check_in_iclass(client(), aid, quiet=True)
                st.rerun()
        hist = state.submissions(aid)
        if hist:
            st.markdown("**History**")
            label = {"precheck": "🔍 Checked", "draft": "💾 Saved as draft", "submitted": "📤 Submitted via agent",
                     "iclass": "☁️ Checked in iClass"}
            for h in hist:
                v = (h["report"] or {}).get("verdict")
                st.markdown(f"- {label.get(h['stage'], h['stage'])} · {', '.join(h['files'])} · {local(h['ts'])}"
                            + (f" · {'✅ ready' if v == 'ready' else '⚠️ review' if v == 'review' else '❌ problems'}" if v else ""))


# Pop-up shown before anything is sent: summary, warnings and the 'I have reviewed' tick box.
@st.dialog("Confirm")
def confirm_dialog(aid, files, report, draft):
    a = state.get(aid)
    st.markdown(f"**{'Save as draft' if draft else 'Hand in'}:** {a['title']}  \n<span class='small'>{a['course_name']}</span>",
                unsafe_allow_html=True)
    st.markdown("**Files:** " + ", ".join(n for n, _ in files))
    if report["verdict"] == "problems":
        st.error(f"The check found {report['fails']} problem(s). You can still submit, but consider fixing them first.")
    elif report["verdict"] == "review":
        st.warning(f"The check found {report['warns']} thing(s) worth a look.")
    else:
        st.success("Every check passed.")
    for c in report["checks"]:
        if c["check"] in ("Group submission", "Resubmission") and c["status"] != "pass":
            st.warning(f"{c['check']}: {c['detail']}")
    if draft:
        st.info("This uploads the file as a **draft**. Your instructor won't receive it until you hand it in.")
    ok = st.checkbox("I have reviewed this file and want to " + ("save it as a draft." if draft else "hand it in now."))
    if st.button("Save draft" if draft else "Hand in now", type="primary", disabled=not ok, width="stretch"):
        with st.spinner("Uploading to iClass…"):
            res = submitter.submit(client(), aid, files, confirmed=ok, draft=draft)
        if res["ok"]:
            st.session_state["flash"] = ("success", res["message"])
        else:
            st.session_state["flash"] = ("error", f"Not submitted: {res['message']}")
        st.rerun()


# Table of every check and submission.
def page_submissions():
    st.title("📬 Submissions & checks")
    subs = state.submissions()
    if not subs:
        st.caption("Nothing yet. Checks and submissions you make will appear here.")
        return
    titles = {a["id"]: a["title"] for a in state.all_assignments()}
    label = {"precheck": "🔍 Checked", "draft": "💾 Draft saved", "submitted": "📤 Submitted via agent",
             "iclass": "☁️ Checked in iClass"}
    verdict = {"ready": "✅ Ready", "review": "⚠️ Review", "problems": "❌ Problems"}
    df = pd.DataFrame([{"When": local(s["ts"]), "Assignment": titles.get(s["assignment_id"], s["assignment_id"]),
                        "What": label.get(s["stage"], s["stage"]), "Files": ", ".join(s["files"]),
                        "Result": verdict.get((s["report"] or {}).get("verdict"), "-")} for s in subs])
    st.dataframe(df, hide_index=True, width="stretch")


# Settings: iClass connection, how the agent helps (fixed assist only), reminder timing.
def page_settings():
    st.title("⚙️ Settings")
    cfg = load_config()

    st.subheader("iClass connection")
    try:
        courses = client().list_courses()
        st.success(f"Connected to iClass · {len(courses)} current courses")
    except LMSError as e:
        courses = []
        client.clear()
        st.error(f"Can't reach iClass: {e}")
    ev = state.events(limit=300)
    last = next((e for e in ev if e["stage"] in ("monitor", "agent")), None)
    st.caption(f"Agent last checked: {local(last['ts']) if last else 'never'} · checks iClass every "
               f"{cfg.get('poll_seconds', 300) // 60} min")
    if st.button("🔄 Check iClass now", help="Runs one full pass. Avoid this while run_agent.py is running."):
        import run_agent
        with st.spinner("Checking iClass and preparing new assignments…"):
            run_agent.sweep(client())
        st.toast("Done")

    st.subheader("How the agent helps")
    with st.container(border=True):
        st.markdown("**🧩 Assist only** - this is fixed and can't be changed.")
        st.markdown("- The agent explains what each assignment asks and gives you an **outline, ideas and a self-check list**.\n"
                    "- It **never writes your final work**, and its outline can't be submitted.\n"
                    "- If an instructor forbids AI, the agent automatically does even less: only a checklist and schedule, "
                    "and your work is checked without AI.\n"
                    "- **Nothing is sent to iClass without your confirmation** (Check my work → confirm box → tick).")
    if courses:
        rows = state.all_assignments()
        forb = {a["course_id"] for a in rows if a.get("policy") == "forbidden"}
        st.dataframe(pd.DataFrame([{"Course": c["name"],
                                    "Open assignments": sum(a["course_id"] == c["id"] and a["status"] not in ("submitted", "missed") for a in rows),
                                    "Agent help": "📝 Checklist only (instructor forbids AI)" if c["id"] in forb else "🧩 Assist only"}
                                   for c in courses]), hide_index=True, width="stretch")

    st.subheader("Reminders")
    esc = st.slider("Remind me this many hours before a deadline", 1, 72, int(cfg.get("escalate_hours", 24)))
    if esc != cfg.get("escalate_hours"):
        save_config(cfg | {"escalate_hours": esc})
        st.toast("Saved")


# Register the pages for the sidebar menu (st.navigation), show any message from the last action, then run the page.
PAGES = {
    "home": st.Page(page_home, title="Home", icon="🏠", default=True),
    "assignment": st.Page(page_assignment, title="Assignment", icon="📝", url_path="assignment"),
    "submissions": st.Page(page_submissions, title="Submissions", icon="📬", url_path="submissions"),
    "settings": st.Page(page_settings, title="Settings", icon="⚙️", url_path="settings"),
}

flash = st.session_state.pop("flash", None)
if flash:
    (st.success if flash[0] == "success" else st.error)(flash[1])
st.navigation(list(PAGES.values())).run()
