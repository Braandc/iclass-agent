"""Turn the agent's Markdown draft into a .docx the student can upload to iClass."""

import io
import re

from docx import Document


# Copy **bold** text from Markdown into a Word paragraph.
def _add_runs(par, text: str) -> None:
    # **bold** and *italic*
    for part in re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*)", text):
        if part.startswith("**") and part.endswith("**"):
            par.add_run(part[2:-2]).bold = True
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            par.add_run(part[1:-1]).italic = True
        elif part:
            par.add_run(part)


# Turn the Markdown outline into a Word (.docx) file for download.
def to_docx(markdown: str, title: str | None = None) -> bytes:
    doc = Document()
    if title:
        doc.add_heading(title, level=1)
    for line in markdown.splitlines():
        s = line.strip()
        if not s or s == "---":
            continue
        m = re.match(r"^(#{1,4})\s+(.*)", s)
        if m:
            doc.add_heading(m.group(2), level=min(len(m.group(1)) + (1 if title else 0), 4))
        elif re.match(r"^[-*]\s+", s):
            _add_runs(doc.add_paragraph(style="List Bullet"), re.sub(r"^[-*]\s+(\[.\]\s*)?", "", s))
        elif re.match(r"^\d+[.)]\s+", s):
            _add_runs(doc.add_paragraph(style="List Number"), re.sub(r"^\d+[.)]\s+", "", s))
        else:
            _add_runs(doc.add_paragraph(), s)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
