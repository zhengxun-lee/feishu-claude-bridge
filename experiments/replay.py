"""Exercise a real interactive Claude Code with a local, deterministic Messages API."""

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bridge_v2.control import recover, start
from bridge_v2.session import Refused, single_writer


class ModelFixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "count_tokens" in self.path:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"input_tokens": 1}')
            return
        messages = request.get("messages", [])
        last = (
            json.dumps(messages[-1]["content"], ensure_ascii=False) if messages else ""
        )
        if "BRIDGE_PAUSE" in last:
            self.server.paused.set()
            self.server.release.wait(30)
        answer = "FIXTURE_DEFAULT"
        block = None
        if "BRIDGE_LOCAL" in last:
            answer = "LOCAL_OK"
        if "BRIDGE_REMOTE 手机续问" in last:
            answer = (
                "REMOTE_OK" if "LOCAL_OK" in json.dumps(messages[:-1]) else "NO_CONTEXT"
            )
        if "BRIDGE_EDIT" in last and hasattr(self.server, "edit_path"):
            block = {
                "type": "tool_use",
                "id": "toolu_" + uuid.uuid4().hex,
                "name": "Read",
                "input": {"file_path": str(self.server.edit_path)},
            }
        if (
            "tool_result" in last
            and "FIXTURE_BEFORE" in last
            and hasattr(self.server, "edit_path")
        ):
            block = {
                "type": "tool_use",
                "id": "toolu_" + uuid.uuid4().hex,
                "name": "Edit",
                "input": {
                    "file_path": str(self.server.edit_path),
                    "old_string": "FIXTURE_BEFORE",
                    "new_string": "FIXTURE_AFTER",
                },
            }
        if "BRIDGE_ASK" in last:
            block = {
                "type": "tool_use",
                "id": "toolu_" + uuid.uuid4().hex,
                "name": "AskUserQuestion",
                "input": {
                    "questions": [
                        {
                            "question": "BRIDGE_QUESTION?",
                            "header": "Pick",
                            "multiSelect": False,
                            "options": [
                                {"label": "Alpha", "description": "First"},
                                {"label": "Beta", "description": "Second"},
                            ],
                        }
                    ]
                },
            }
        if "tool_result" in last and "Alpha" in last:
            answer = "CHOICE_OK"
        if "tool_result" in last and "Beta" in last and "Alpha" not in last:
            answer = "BETA_OK"
        if "BRIDGE_RETURN" in last:
            answer = (
                "LOCAL_AGAIN"
                if "REMOTE_OK" in json.dumps(messages[:-1])
                else "NO_CONTEXT"
            )
        if "BRIDGE_PAUSE" in last:
            answer = "NOT_INTERRUPTED"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        try:
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            return

        def emit(kind, **data):
            payload = json.dumps({"type": kind, **data})
            self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode())
            self.wfile.flush()

        try:
            emit(
                "message_start",
                message={
                    "id": "msg_" + uuid.uuid4().hex,
                    "role": "assistant",
                    "type": "message",
                    "model": request["model"],
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 10, "output_tokens": 0},
                },
            )
            if block:
                emit(
                    "content_block_start", index=0, content_block={**block, "input": {}}
                )
                delta = {
                    "type": "input_json_delta",
                    "partial_json": json.dumps(block["input"]),
                }
            else:
                emit(
                    "content_block_start",
                    index=0,
                    content_block={"type": "text", "text": ""},
                )
                delta = {"type": "text_delta", "text": answer}
            emit("content_block_delta", index=0, delta=delta)
            emit("content_block_stop", index=0)
            emit(
                "message_delta",
                delta={
                    "stop_reason": "tool_use" if block else "end_turn",
                    "stop_sequence": None,
                },
                usage={"output_tokens": 6},
            )
            emit("message_stop")
        except (BrokenPipeError, ConnectionResetError):
            pass  # Expected when Escape cancels a stalled request.


def wait_for(read, match, timeout=12):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = read()
        if match(last):
            return last
        time.sleep(0.15)
    raise TimeoutError(f"Expected state not observed. Last observation: {last}")


def local_input(agent, prompt):
    # Simulate typing on the desktop side of this fixture only.
    agent.tmux("send-keys", "-t", agent.pane, "-l", prompt)
    time.sleep(0.3)
    agent.tmux("send-keys", "-t", agent.pane, "Enter")


@single_writer
def choose_demo_option(agent, expected):
    # Deliberately restricted to the replay fixture. Real approvals need a
    # structured request ID and an atomic decision, not TUI matching.
    current = agent.snapshot()
    if (
        current != expected
        or current.status != "waiting"
        or current.waiting_for != "input needed"
        or "BRIDGE_QUESTION" not in current.screen
        or not re.search(r"❯\s*1\.\s*Alpha", current.screen)
    ):
        raise Refused("Stale or unknown question")
    agent.verify()
    agent.tmux("send-keys", "-t", agent.pane, "Enter")


def exercise(agent, server, project):
    def idle(marker):
        wait_for(
            agent.snapshot,
            lambda s: s.status == "idle" and s.composer() == "" and marker in s.screen,
        )
        print("OK", marker or "ready", flush=True)

    ready(agent, project)
    idle("")
    print("session", agent.session_id, "pid", agent.pid, "pane", agent.pane, flush=True)
    local_input(agent, "BRIDGE_LOCAL")
    idle("LOCAL_OK")

    # Terminal B is an independent client, with no in-memory reference to A.
    def controller(*args):
        return subprocess.run(
            [sys.executable, "-m", "bridge_v2.control", *args],
            cwd=Path(__file__).resolve().parents[1],
            env=agent.env,
            text=True,
            check=True,
            stdout=subprocess.PIPE,
            timeout=15,
        ).stdout

    if agent.session_id not in controller("list") or "LOCAL_OK" not in controller(
        "show", agent.session_id
    ):
        raise AssertionError("Another controller failed to discover the live session")
    started = time.monotonic()
    controller("send", agent.session_id, "BRIDGE_REMOTE 手机续问")
    print("OK rediscovered from a fresh controller", flush=True)
    idle("REMOTE_OK")
    print(
        f"send to observed reply (local fixture): {time.monotonic() - started:.3f}s",
        flush=True,
    )
    agent.send("BRIDGE_ASK")
    choice = wait_for(
        agent.snapshot,
        lambda s: s.status == "waiting" and "BRIDGE_QUESTION" in s.screen,
    )
    print("waiting", choice.waiting_for, flush=True)
    agent = recover(agent.session_id, agent.env)
    choose_demo_option(agent, choice)
    idle("CHOICE_OK")
    try:
        choose_demo_option(agent, choice)
    except Refused:
        print("OK stale question refused", flush=True)
    else:
        raise AssertionError("Stale choice accepted")
    agent.send("BRIDGE_PAUSE")
    if not server.paused.wait(8):
        raise TimeoutError(agent.screen())
    wait_for(agent.snapshot, lambda s: s.status == "busy")
    agent.interrupt()
    after = wait_for(
        agent.snapshot,
        lambda s: s.status == "idle" and s.composer() in ("", "BRIDGE_PAUSE"),
    )
    if after.composer() == "BRIDGE_PAUSE":
        # This CLI restores interrupted text as a draft. Remote must leave it alone.
        try:
            agent.send("do not append")
        except Refused:
            print("OK interrupted draft protected", flush=True)
        else:
            raise AssertionError("Draft overwritten")
        # Local test keyboard explicitly clears its own known draft.
        agent.tmux("send-keys", "-t", agent.pane, "C-u")
    wait_for(agent.snapshot, lambda s: s.status == "idle" and s.composer() == "")
    print("OK interrupted", flush=True)
    server.release.set()
    local_input(agent, "BRIDGE_RETURN")
    idle("LOCAL_AGAIN")
    events = [
        json.loads(line)
        for line in (Path(agent.env["HOME"]) / "events.jsonl").read_text().splitlines()
    ]
    if {event["session_id"] for event in events} != {agent.session_id}:
        raise AssertionError("Unexpected session change")
    if not any(e["tool_name"] == "AskUserQuestion" for e in events):
        raise AssertionError("No structured question hook")
    print("hooks:", [e["hook_event_name"] for e in events])
    if "NOT_INTERRUPTED" in agent.screen():
        raise AssertionError("Interrupted answer delivered")


def ready(agent, project):
    screen = wait_for(
        agent.screen,
        lambda s: (
            "Yes, I trust this folder" in s
            or ("\n❯" in s and "────" in s and "Accessing workspace" not in s)
        ),
    )
    if "Yes, I trust this folder" in screen:
        if str(project) not in screen or "❯ No, exit" not in screen:
            raise Refused("Unexpected workspace prompt")
        time.sleep(1.25)
        agent.tmux("send-keys", "-t", agent.pane, "Down")
        wait_for(agent.screen, lambda s: "❯ Yes, I trust this folder" in s)
        agent.tmux("send-keys", "-t", agent.pane, "Enter")
    wait_for(
        agent.screen,
        lambda s: "────" in s and "❯" in s and "trust this folder" not in s,
    )


@contextmanager
def fixture():
    with (
        tempfile.TemporaryDirectory(prefix="cc-bridge-") as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), ModelFixture) as server,
    ):
        home = Path(tmp)
        project = home / "demo"
        project.mkdir()
        (home / ".claude").mkdir()
        (home / ".claude.json").write_text(
            json.dumps(
                {
                    "hasCompletedOnboarding": True,
                    "theme": "dark",
                }
            )
        )
        env = {
            "HOME": tmp,
            "LANG": "C.UTF-8",
            "PATH": os.environ["PATH"],
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
            "ANTHROPIC_AUTH_TOKEN": "dummy",
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
        }
        subprocess.run(["git", "init", "-q", str(project)], env=env, check=True)
        server.paused = threading.Event()
        server.release = threading.Event()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield env, project, server
        finally:
            server.release.set()
            # tmux can exit before the CLI flushes its last transcript entry.
            # Wait for our fixture processes before disposing of their temp HOME.
            processes = []
            for socket in home.glob(".cache/feishu-bridge-lab/*/cc.sock"):
                binding = socket.with_name("binding.json")
                if binding.exists():
                    pid = json.loads(binding.read_text())["pid"]
                    processes.append(Path(f"/proc/{pid}/exe"))
                subprocess.run(
                    ["tmux", "-S", str(socket), "kill-server"],
                    check=False,
                    env=env,
                    capture_output=True,
                )
            server.shutdown()
            wait_for(lambda: all(not p.exists() for p in processes), bool, timeout=10)


def fixture_agent(env, project, settings, *, tools="AskUserQuestion"):
    return start(
        env,
        project,
        (
            "--settings",
            json.dumps(settings),
            "--model",
            "claude-sonnet-4-6",
            "--strict-mcp-config",
            "--tools",
            tools,
            "--setting-sources",
            "",
            "--permission-mode",
            "default",
        ),
    )


def run():
    with fixture() as (env, project, server):
        hook = shlex.join(
            [sys.executable, str(Path(__file__).with_name("record_hook.py"))]
        )
        hooks = {
            name: [{"hooks": [{"type": "command", "command": hook}]}]
            for name in ("UserPromptSubmit", "PreToolUse", "Stop")
        }
        agent = fixture_agent(env, project, {"hooks": hooks})
        exercise(agent, server, project)
    try:
        agent.send("must never reach a shell")
    except (Refused, FileNotFoundError):
        print("OK exited session rejected")
    else:
        raise AssertionError("Exited session accepted input")


if __name__ == "__main__":
    run()
