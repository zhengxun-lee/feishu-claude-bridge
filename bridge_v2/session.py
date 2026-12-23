"""Manage only a single dedicated tmux pane per socket."""

import fcntl
import json
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path


class Refused(RuntimeError):
    """No default target or fallback to an interactive shell."""


@dataclass(frozen=True)
class Snapshot:
    status: str
    screen: str
    waiting_for: str | None = None

    def composer(self):
        # Only recognize the tested one-line Claude Code composer between two rules.
        lines = self.screen.splitlines()
        for i in range(len(lines) - 2, max(0, len(lines) - 6), -1):
            if (
                lines[i].startswith("❯")
                and lines[i - 1].startswith("────")
                and lines[i + 1].startswith("────")
            ):
                return lines[i][1:].strip()
        return None


def valid_prompt(text):
    return bool(
        text
        and len(text) <= 45
        and text.isprintable()
        and text.strip() == text
        and not text.startswith(("/", "!", "?", "#", "@"))
    )


def single_writer(action):
    """Serialize local controller processes, never queue a stale keystroke."""

    @wraps(action)
    def guarded(self, *args, **kwargs):
        with (self.socket.parent / "controller.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Refused("Another controller is active") from exc
            return action(self, *args, **kwargs)

    return guarded


@dataclass(frozen=True)
class ManagedSession:
    socket: Path
    env: dict[str, str] = field(repr=False)
    session_id: str
    pane: str
    pid: int
    executable: Path

    @classmethod
    def start(cls, socket, env, cwd, session_id, extra_args=()):
        if socket.exists() or socket.parent.stat().st_mode & 0o077:
            raise Refused("Use a new socket in a private directory")
        executable = shutil.which("claude", path=env["PATH"])
        if not executable:
            raise Refused("Claude Code is required")
        # tmux executes a multi-argument command directly. No parent shell remains
        # to receive late keystrokes if Claude exits.
        result = subprocess.run(
            [
                "tmux",
                "-S",
                str(socket),
                "-f",
                "/dev/null",
                "new-session",
                "-d",
                "-x",
                "110",
                "-y",
                "34",
                "-s",
                "bridge",
                "-P",
                "-F",
                "#{pane_id} #{pane_pid}",
                "-c",
                str(cwd),
                executable,
                "--session-id",
                session_id,
                *extra_args,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=8,
            check=True,
        )
        pane, pid = result.stdout.split()
        return cls(socket, env, session_id, pane, int(pid), Path(executable).resolve())

    def tmux(self, *args):
        result = subprocess.run(
            ["tmux", "-S", str(self.socket), *args],
            check=False,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=4,
        )
        if result.returncode:
            raise Refused("Managed pane is unavailable")
        return result.stdout

    def verify(self):
        info = self.tmux(
            "display-message",
            "-p",
            "-t",
            self.pane,
            "#{pane_id} #{pane_pid} #{pane_dead} #{pane_in_mode}",
        ).strip()
        if (
            info != f"{self.pane} {self.pid} 0 0"
            or Path(f"/proc/{self.pid}/exe").resolve() != self.executable
        ):
            raise Refused("Pane identity changed or pane is not interactive")

    def screen(self):
        self.verify()
        return self.tmux("capture-pane", "-p", "-t", self.pane).rstrip()

    def snapshot(self, *, include_screen=True):
        self.verify()
        result = subprocess.run(
            [str(self.executable), "agents", "--json"],
            env=self.env,
            cwd=self.env["HOME"],
            check=True,
            text=True,
            capture_output=True,
            timeout=6,
        )
        for item in json.loads(result.stdout):
            if (
                item.get("sessionId") == self.session_id
                and item.get("pid") == self.pid
                and item.get("kind") == "interactive"
            ):
                return Snapshot(
                    item.get("status", "unknown"),
                    self.screen() if include_screen else "",
                    item.get("waitingFor"),
                )
        raise Refused("Session identity not found")

    @single_writer
    def send(self, text, *, guard=None):
        if not valid_prompt(text):
            raise Refused("Only short, single-line prompts are supported")
        before = self.snapshot()
        if before.status != "idle" or before.composer() != "":
            raise Refused("Agent is not idle or a local draft is present")
        self.verify()
        if guard:
            guard()
        self.tmux("send-keys", "-t", self.pane, "-l", "--", text)
        # Never resubmit on an ambiguous result. Leave the draft for local review.
        time.sleep(0.25)
        current = self.snapshot()
        if current.status != "idle" or current.composer() != text:
            raise Refused("Unexpected terminal echo, no Enter sent")
        self.verify()
        if guard:
            guard()
        self.tmux("send-keys", "-t", self.pane, "Enter")

    @single_writer
    def interrupt(self, *, guard=None):
        if self.snapshot().status != "busy":
            raise Refused("Only interrupt a busy session")
        self.verify()
        if guard:
            guard()
        self.tmux("send-keys", "-t", self.pane, "Escape")
