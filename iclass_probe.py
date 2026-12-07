"""READ-ONLY probe of the real iClass API: logs in, makes GET requests only, saves the answers
to data/iclass_probe/ so the real connector can be mapped to the right fields.

  .venv/bin/python iclass_probe.py
"""

import json
import sys

from agent.config import DATA_DIR
from agent.iclass_auth import ICLASS, LoginError, check, login

OUT = DATA_DIR / "iclass_probe"
OUT.mkdir(exist_ok=True)


def shape(x, depth=0):
    """Describe the structure (keys and types) without printing the content."""
    if depth > 3:
        return "…"
    if isinstance(x, dict):
        return {k: shape(v, depth + 1) for k, v in list(x.items())[:25]}
    if isinstance(x, list):
        return [shape(x[0], depth + 1), f"({len(x)} items)"] if x else []
    return type(x).__name__


# Read-only GET request to the iClass API.
def get(s, path, name):
    r = s.get(ICLASS + path, timeout=20)
    print(f"GET {path} -> {r.status_code}")
    if r.status_code == 200 and "json" in r.headers.get("content-type", ""):
        data = r.json()
        (OUT / f"{name}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False))
        return data
    return None


# Log in and print the structure of each API endpoint (used once to map the API).
def main():
    try:
        s = login()
        profile = check(s)
    except LoginError as e:
        sys.exit(f"Login failed: {e}")
    uid = profile.get("id")
    print(f"Logged in OK (user id {uid}).")
    (OUT / "profile_shape.json").write_text(json.dumps(shape(profile), indent=1))

    courses = (get(s, f"/api/users/{uid}/courses", "user_courses")
               or get(s, "/api/my-courses", "my_courses"))
    get(s, "/api/todos", "todos")
    clist = (courses or {}).get("courses", []) if isinstance(courses, dict) else (courses or [])
    print(f"{len(clist)} courses")
    if clist:
        cid = clist[0]["id"]
        acts = get(s, f"/api/courses/{cid}/activities", "course_activities")
        get(s, f"/api/courses/{cid}/homework-activities", "course_homework")
        alist = (acts or {}).get("activities", []) if isinstance(acts, dict) else (acts or [])
        hw = [a for a in alist if a.get("type") == "homework"]
        if hw:
            aid = hw[0]["id"]
            get(s, f"/api/activities/{aid}", "activity_detail")
            get(s, f"/api/activities/{aid}/students/{uid}/submission_list", "submission_list")
        print("activity types:", sorted({a.get("type") for a in alist}))
    shapes = {p.stem: shape(json.loads(p.read_text())) for p in OUT.glob("*.json") if not p.stem.endswith("_shape")}
    (OUT / "shapes.json").write_text(json.dumps(shapes, indent=1, ensure_ascii=False))
    print(f"Saved to {OUT} (structure summary in shapes.json)")


if __name__ == "__main__":
    main()
