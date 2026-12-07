"""Stage 5 - Verify: check the draft against the spec before anything can be submitted.

The agent is assist-only, so it only produces outlines and study briefs. They are checked with
deterministic rules: not empty, every required part covered (outline), checklist present (brief).
word_count() is also used by agent/checker.py on the student's own work.
"""

def word_count(text: str) -> int:
    """Counts words in the body; headings ('## ...') and the disclosure line are not counted."""
    body = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
            and not ln.lower().lstrip("*_ ").startswith(("ai disclosure", "ai use"))]
    return len(" ".join(body).split())


# Stage 5 rules: not empty, every required part covered (outline), checklist present (brief).
def rule_checks(spec: dict, text: str, mode: str) -> list[dict]:
    checks = []
    text = text or ""
    checks.append({"check": "Not empty", "ok": len(text.strip()) > 0, "detail": f"{len(text)} characters"})
    if mode == "assist":
        low = text.lower()
        for sec in spec.get("required_sections", []):
            checks.append({"check": f"Section/part: {sec}", "ok": sec.lower() in low, "detail": ""})
    if mode == "brief_only":
        checks.append({"check": "Brief contains a checklist", "ok": "checklist" in text.lower(), "detail": ""})
    return checks


# Run the rules and turn failures into feedback for the next revision round.
def verify(spec: dict, text: str, mode: str) -> dict:
    rules = rule_checks(spec, text, mode)
    failed_rules = [c for c in rules if not c["ok"]]
    feedback = [f"Fix: {c['check']} ({c['detail']})".replace(" ()", "") for c in failed_rules]
    return {"passed": not failed_rules, "rules": rules, "rubric": [], "feedback": feedback}
