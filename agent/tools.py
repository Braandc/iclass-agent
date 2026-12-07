"""The tools the LLM is allowed to call while working on one assignment.

Deliberately missing: there is NO submit tool. Submitting is decided by
agent/policy.py and done by run_agent.py, never by the model.
"""

from agent.lms_client import LMSError
from agent.verifier import rule_checks, word_count

TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "read_attachment",
        "description": "Read one attachment of this assignment (e.g. lecture notes, rubric, case study).",
        "parameters": {"type": "object", "properties": {"file_name": {"type": "string"}}, "required": ["file_name"]}}},
    {"type": "function", "function": {
        "name": "search_course_files",
        "description": "Search all files posted in this course for lines containing a keyword.",
        "parameters": {"type": "object", "properties": {"keyword": {"type": "string"}}, "required": ["keyword"]}}},
    {"type": "function", "function": {
        "name": "save_draft",
        "description": "Save the full current version of the deliverable (Markdown, use '## ' headings). "
                       "Calling it again replaces the previous version.",
        "parameters": {"type": "object", "properties": {"content": {"type": "string"}}, "required": ["content"]}}},
    {"type": "function", "function": {
        "name": "check_requirements",
        "description": "Run the automatic checks (word count, required headings, disclosure) on the saved draft.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "finish",
        "description": "Call when the saved draft is final for this mode.",
        "parameters": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}}},
]


class Toolbox:
    """Holds the state of one working session (the assignment and the current draft)."""

    # Start a session for one assignment in one mode.
    def __init__(self, lms, a: dict, mode: str, draft: str = ""):
        self.lms, self.a, self.mode = lms, a, mode
        self.draft = draft
        self.finished = False
        self.summary = ""
        self.trace: list[dict] = []

    # List the files attached to the assignment.
    def _course_files(self) -> list[str]:
        files = set(self.a["detail"].get("attachments", []))
        try:
            for act in self.lms.list_activities(self.a["course_id"]):
                files.update(self.lms.get_activity(act["id"]).get("attachments", []))
        except LMSError:
            pass
        return sorted(files)

    # Tool: return the text of one attachment.
    def read_attachment(self, file_name: str) -> str:
        if file_name not in self._course_files():
            return f"Error: '{file_name}' is not a file in this course. Available: {self._course_files()}"
        return self.lms.get_file(file_name)[:6000]

    # Tool: find attachment passages that mention a keyword.
    def search_course_files(self, keyword: str) -> str:
        hits = []
        for f in self._course_files():
            for line in self.lms.get_file(f).splitlines():
                if keyword.lower() in line.lower():
                    hits.append(f"{f}: {line.strip()}")
        return "\n".join(hits[:15]) or f"No lines containing '{keyword}'."

    # Tool: save the current outline/brief.
    def save_draft(self, content: str) -> str:
        self.draft = content
        return f"Saved. {word_count(content)} words (headings and disclosure not counted)."

    # Tool: run the rule checks on the saved outline so the model can fix gaps itself.
    def check_requirements(self) -> str:
        if not self.draft:
            return "No draft saved yet."
        lines = [f"{'PASS' if c['ok'] else 'FAIL'} - {c['check']} {c['detail']}" for c in
                 rule_checks(self.a["spec"], self.draft, self.mode)]
        return "\n".join(lines)

    # Tool: the model says it is done.
    def finish(self, summary: str) -> str:
        self.finished = True
        self.summary = summary
        return "Done."

    # Run the tool the model asked for and record it in the trace.
    def call(self, name: str, args: dict) -> str:
        fn = {"read_attachment": self.read_attachment, "search_course_files": self.search_course_files,
              "save_draft": self.save_draft, "check_requirements": self.check_requirements,
              "finish": self.finish}.get(name)
        if fn is None:
            result = f"Error: unknown tool '{name}'."
        else:
            try:
                result = fn(**args)
            except TypeError as e:
                result = f"Error: wrong arguments for {name}: {e}"
            except LMSError as e:
                result = f"Error: {e}"
        self.trace.append({"tool": name, "args": {k: (v[:80] + "…" if isinstance(v, str) and len(v) > 80 else v)
                                                   for k, v in args.items()}, "result": result[:200]})
        return result
