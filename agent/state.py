"""The agent's memory: a small SQLite database shared by the agent and the dashboard.

assignments  one row per homework the agent has seen, with everything it produced
events       the audit log: every decision the agent makes, with a timestamp
"""

import json
import os
import sqlite3
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone

from agent.config import DATA_DIR


# Which SQLite file to use (tests set AGENT_TEST_DB so the real data is never touched).
def db_file():
    return Path(os.environ["AGENT_TEST_DB"]) if os.getenv("AGENT_TEST_DB") else DATA_DIR / "agent.db"

# Status flow:
#   detected -> interpreted -> planned -> drafted -> awaiting_approval -> approved -> submitted
#   forbidden courses:   ... -> brief_ready          (never submitted by the agent)
#   problems:            failed, missed, needs_review
STATUSES = ["detected", "interpreted", "planned", "drafted", "awaiting_approval", "approved",
            "submitted", "brief_ready", "needs_review", "failed", "missed"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY,           -- the LMS activity id
    course_id INTEGER, course_name TEXT, title TEXT,
    end_time TEXT, lms_created_at TEXT, lms_updated_at TEXT,
    content_hash TEXT,
    status TEXT,
    policy TEXT,
    detail_json TEXT, spec_json TEXT, plan_json TEXT,
    draft TEXT, final_text TEXT, verify_json TEXT, receipt_json TEXT,
    revisions INTEGER DEFAULT 0,
    escalated INTEGER DEFAULT 0,
    first_seen TEXT, updated TEXT
);
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    assignment_id INTEGER, ts TEXT,
    stage TEXT,                       -- 'precheck' | 'draft' | 'submitted' | 'iclass' (found in iClass)
    files TEXT, sha256 TEXT,
    report_json TEXT, receipt_json TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT, assignment_id INTEGER, stage TEXT, message TEXT, data_json TEXT
);
"""

JSON_COLS = {"detail_json", "spec_json", "plan_json", "verify_json", "receipt_json"}


# Current time as an ISO string (UTC).
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# Open the database and create the tables (assignments, events, submissions) if they don't exist.
@contextmanager
def connect():
    con = sqlite3.connect(db_file(), timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    try:
        yield con
        con.commit()
    finally:
        con.close()


# Turn a database row back into a dict, decoding the JSON columns.
def _decode(row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for col in JSON_COLS:
        if d.get(col):
            d[col.removesuffix("_json")] = json.loads(d[col])
        else:
            d[col.removesuffix("_json")] = None
    return d


# Read one assignment.
def get(aid: int) -> dict | None:
    with connect() as con:
        return _decode(con.execute("SELECT * FROM assignments WHERE id=?", (aid,)).fetchone())


# All assignments, earliest deadline first.
def all_assignments() -> list[dict]:
    with connect() as con:
        rows = con.execute("SELECT * FROM assignments ORDER BY end_time").fetchall()
    return [_decode(r) for r in rows]


# Assignments in the given statuses, earliest deadline first.
def by_status(*statuses: str) -> list[dict]:
    q = ",".join("?" * len(statuses))
    with connect() as con:
        rows = con.execute(f"SELECT * FROM assignments WHERE status IN ({q}) ORDER BY end_time", statuses).fetchall()
    return [_decode(r) for r in rows]


def upsert(aid: int, **fields) -> None:
    """Insert or update one assignment. Dict/list values are stored as JSON."""
    vals = {}
    for k, v in fields.items():
        if k in {c.removesuffix("_json") for c in JSON_COLS} and not k.endswith("_json"):
            k = k + "_json"
        vals[k] = json.dumps(v, ensure_ascii=False) if k in JSON_COLS and v is not None else v
    vals["updated"] = now_iso()
    with connect() as con:
        exists = con.execute("SELECT 1 FROM assignments WHERE id=?", (aid,)).fetchone()
        if exists:
            sets = ", ".join(f"{k}=?" for k in vals)
            con.execute(f"UPDATE assignments SET {sets} WHERE id=?", (*vals.values(), aid))
        else:
            vals["id"] = aid
            vals.setdefault("first_seen", vals["updated"])
            cols = ", ".join(vals)
            con.execute(f"INSERT INTO assignments ({cols}) VALUES ({','.join('?' * len(vals))})", tuple(vals.values()))


# Audit log: record one thing the agent did.
def log(aid: int | None, stage: str, message: str, data=None) -> None:
    with connect() as con:
        con.execute("INSERT INTO events (ts, assignment_id, stage, message, data_json) VALUES (?,?,?,?,?)",
                    (now_iso(), aid, stage, message, json.dumps(data, ensure_ascii=False) if data is not None else None))
    print(f"[{stage:>10}] #{aid if aid is not None else '-'} {message}", flush=True)


# Read the audit log, newest first.
def events(aid: int | None = None, limit: int = 200) -> list[dict]:
    with connect() as con:
        if aid is None:
            rows = con.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        else:
            rows = con.execute("SELECT * FROM events WHERE assignment_id=? ORDER BY id", (aid,)).fetchall()
    return [dict(r) | {"data": json.loads(r["data_json"]) if r["data_json"] else None} for r in rows]


# Delete all saved data (run_agent.py --reset).
def reset() -> None:
    f = db_file()
    if f.exists():
        f.unlink()
    for suffix in ("-wal", "-shm"):
        p = f.with_name(f.name + suffix)
        if p.exists():
            p.unlink()


# Save one check or submission (stage, file names, file hashes, report, iClass receipt).
def add_submission(aid: int, stage: str, files: list[str], sha256: str, report=None, receipt=None) -> int:
    with connect() as con:
        cur = con.execute("INSERT INTO submissions (assignment_id, ts, stage, files, sha256, report_json, receipt_json)"
                          " VALUES (?,?,?,?,?,?,?)",
                          (aid, now_iso(), stage, json.dumps(files, ensure_ascii=False), sha256,
                           json.dumps(report, ensure_ascii=False) if report is not None else None,
                           json.dumps(receipt, ensure_ascii=False) if receipt is not None else None))
        return cur.lastrowid


# Read saved checks/submissions, newest first, optionally for one assignment.
def submissions(aid: int | None = None) -> list[dict]:
    with connect() as con:
        q = "SELECT * FROM submissions" + (" WHERE assignment_id=?" if aid is not None else "") + " ORDER BY id DESC"
        rows = con.execute(q, (aid,) if aid is not None else ()).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["files"] = json.loads(d["files"] or "[]")
        d["report"] = json.loads(d.pop("report_json")) if d.get("report_json") else None
        d["receipt"] = json.loads(d.pop("receipt_json")) if d.get("receipt_json") else None
        out.append(d)
    return out
