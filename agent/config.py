"""Settings the student controls (config.json). The dashboard can change them too."""

import json
import os
from pathlib import Path

ROOT = Path(__file__).parent.parent
CONFIG_FILE = Path(os.getenv("AGENT_CONFIG", ROOT / "config.json"))  # the evaluation uses its own
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)


# Read config.json (poll interval, reminder hours...) into a dict.
def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text())


# Write the settings dict back to config.json (used by the dashboard's Settings page).
def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2) + "\n")
