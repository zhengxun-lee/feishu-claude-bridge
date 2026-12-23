"""Computer-side veto shared by the bridge and the standalone CLI hook."""

import fcntl
import json
import re
import uuid


def policy(folder):
    try:
        value = (folder / "control.policy").read_text()
    except FileNotFoundError:
        return "open"
    if not re.fullmatch(r"(open|locked)-[0-9a-f]{32}", value):
        raise ValueError("控制状态无效，请在电脑端重新设置。")
    return value


def set_locked(folder, locked):
    # Serialize with send/interrupt, including the echo check before Enter.
    with (folder / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        grant = json.loads((folder / "share.json").read_text())
        if grant["sid"] != folder.name or not grant["control"]:
            raise ValueError("此会话没有共享控制权。")
        generation = uuid.uuid4().hex
        pending = folder / (".policy-" + generation)
        pending.write_text(("locked-" if locked else "open-") + generation)
        pending.replace(folder / "control.policy")
