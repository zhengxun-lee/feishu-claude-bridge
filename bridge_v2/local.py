"""User-initiated sharing of explicitly managed sessions only."""

import json
import os
import shlex
import subprocess
import sys
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from .control import recover, registry, session_env, start
from .session import Refused


@dataclass(frozen=True)
class Grant:
    sid: str
    pid: int
    label: str
    app: str
    owner: str
    replies: bool
    control: bool
    questions: bool = False
    review_edits: bool = False
    diff_root: str = ""
    diff_id: str = ""


def hook_config(*, replies=False, questions=False, review_edits=False):
    cmd = shlex.join([sys.executable, str(Path(__file__).with_name("hook.py"))])
    events = ["UserPromptSubmit", "Stop", "StopFailure"]
    if replies:
        events.append("PreToolUse")
    hooks = {
        name: [{"hooks": [{"type": "command", "command": cmd, "timeout": 3}]}]
        for name in events
    }
    tools = []
    if questions:
        tools.append("AskUserQuestion")
    if review_edits:
        tools.append("Edit")
    if tools:
        hooks["PermissionRequest"] = [
            {
                "matcher": "^(" + "|".join(tools) + ")$",
                "hooks": [{"type": "command", "command": cmd, "timeout": 100}],
            }
        ]
    return {"hooks": hooks}


def share(
    agent,
    label,
    app,
    owner,
    replies=False,
    control=False,
    *,
    questions=False,
    review_edits=False,
    diff_root="",
    diff_id="",
):
    if not (label and label.isprintable() and len(label) <= 32):
        raise ValueError("会话名应为 1 到 32 个可打印字符")
    grant = Grant(
        agent.session_id,
        agent.pid,
        label,
        app,
        owner,
        replies,
        control,
        questions,
        review_edits,
        diff_root,
        diff_id,
    )
    path = agent.socket.parent / "share.json"
    with path.open("x") as stream:
        json.dump(asdict(grant), stream)
    return grant


def launch(
    label,
    app,
    owner,
    replies,
    control,
    *,
    questions=False,
    review_edits=False,
    diff=False,
):
    if not (label and label.isprintable() and len(label) <= 32):
        raise ValueError("会话名应为 1 到 32 个可打印字符")
    env = session_env(os.environ)
    options = {"questions": questions, "review_edits": review_edits}
    review = {}
    if diff:
        from .review import identity

        folder = Path.cwd().resolve(strict=True)
        review = {"diff_root": str(folder), "diff_id": identity(folder)}
    agent = start(
        env,
        Path.cwd(),
        ("--settings", json.dumps(hook_config(replies=replies, **options))),
    )
    share(agent, label, app, owner, replies, control, **options, **review)
    print(f"已共享会话 {label} · {agent.session_id[:8]}", flush=True)
    os.execvpe(
        "tmux", ["tmux", "-S", str(agent.socket), "attach-session", "-t", "bridge"], env
    )


class Local:
    def __init__(self, env, app, owner):
        self.env = session_env(env)
        self.root = registry(env)
        self.app, self.owner = app, owner

    def load(self, sid):
        path = self.root / str(uuid.UUID(sid)) / "share.json"
        grant = Grant(**json.loads(path.read_text()))
        if (grant.sid, grant.app, grant.owner) != (sid, self.app, self.owner):
            raise Refused("Share does not match")
        return grant

    def connect(self, grant):
        if self.load(grant.sid) != grant:
            raise Refused("Share changed")
        agent = recover(grant.sid, self.env)
        if agent.pid != grant.pid:
            raise Refused("Process changed")
        return agent

    def turn(self, grant):
        path = self.root / grant.sid / "turn"
        return path.read_text() if path.exists() else ""

    def discover(self):
        items = []
        for path in sorted(self.root.glob("*/share.json")):
            try:
                grant = self.load(path.parent.name)
                self.connect(grant)
                items.append(grant)
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                Refused,
                subprocess.SubprocessError,
            ):
                continue
        return items

    def observe(self, grant):
        # Never request terminal content when collecting remote status.
        agent = self.connect(grant)
        return agent.snapshot(include_screen=False)
