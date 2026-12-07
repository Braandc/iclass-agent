"""Tell the student something. Always logged; also a macOS notification when possible.
(A real deployment could send an email or LINE message here instead.)"""

import platform
import subprocess

from agent import state


# Tell the student: write to the audit log and show a macOS notification banner.
def notify(aid: int | None, title: str, message: str) -> None:
    state.log(aid, "notify", f"{title}: {message}")
    if platform.system() == "Darwin":
        safe = lambda s: s.replace('"', "'").replace("\\", "")
        try:
            subprocess.run(["osascript", "-e", f'display notification "{safe(message)}" with title "{safe(title)}"'],
                           timeout=5, capture_output=True)
        except Exception:
            pass
