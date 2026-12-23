"""Fixture only. Record lifecycle identifiers, never tool arguments or prompts."""

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    raw = json.load(sys.stdin)
    event = {
        key: raw.get(key) for key in ("session_id", "hook_event_name", "tool_name")
    }
    with (Path.home() / "events.jsonl").open("a") as stream:
        stream.write(json.dumps(event) + "\n")
