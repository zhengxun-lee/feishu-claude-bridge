"""Local-only, opt-in controller for sessions launched by the bridge."""

import argparse
import json
import os
import stat
import subprocess
import sys
import uuid
from dataclasses import asdict
from pathlib import Path

from .session import ManagedSession, Refused


def session_env(env):
    """Keep bridge credentials and owner metadata out of CLI child processes."""
    return {key: value for key, value in env.items() if not key.startswith("FEISHU_")}


def registry(env):
    root = Path(env["HOME"]) / ".cache" / "feishu-bridge-lab"
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = root.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise Refused("Expected a private local registry")
    return root


def register(agent):
    # Never serialize env, user prompts, terminal contents or model credentials.
    record = {"pane": agent.pane, "pid": agent.pid, "executable": str(agent.executable)}
    target = registry(agent.env) / agent.session_id / "binding.json"
    with target.open("x") as f:
        json.dump(record, f)


def recover(session_id, env):
    folder = registry(env) / str(uuid.UUID(session_id))
    record = json.loads((folder / "binding.json").read_text())
    agent = ManagedSession(
        folder / "cc.sock",
        env,
        str(uuid.UUID(session_id)),
        record["pane"],
        record["pid"],
        Path(record["executable"]),
    )
    agent.verify()
    return agent


def start(env, cwd, extra_args=()):
    session_id = str(uuid.uuid4())
    folder = registry(env) / session_id
    folder.mkdir(mode=0o700)
    socket = folder / "cc.sock"
    if len(os.fsencode(socket)) > 100:
        raise Refused("tmux socket path is too long")
    agent = ManagedSession.start(socket, env, cwd, session_id, extra_args)
    register(agent)
    return agent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser(
        "start", help="start and attach to a dedicated real Claude Code"
    )
    commands.add_parser("list", help="list live, registered sessions")
    for action in ("attach", "show", "send", "interrupt"):
        command = commands.add_parser(action)
        command.add_argument("id")
        if action == "send":
            command.add_argument("text")
    args = parser.parse_args()
    env = session_env(os.environ)
    if args.action == "list":
        for binding in sorted(registry(env).glob("*/binding.json")):
            try:
                agent = recover(binding.parent.name, env)
                print(
                    agent.session_id,
                    agent.pid,
                    agent.snapshot(include_screen=False).status,
                )
            except (Refused, OSError, ValueError, subprocess.SubprocessError):
                continue
        return
    if args.action == "start":
        agent = start(env, Path.cwd())
        print("Session:", agent.session_id, flush=True)
    else:
        agent = recover(args.id, env)
    if args.action in ("start", "attach"):
        os.execvpe(
            "tmux",
            ["tmux", "-S", str(agent.socket), "attach-session", "-t", "bridge"],
            env,
        )
    elif args.action == "show":
        print(json.dumps(asdict(agent.snapshot()), ensure_ascii=False, indent=2))
    elif args.action == "send":
        agent.send(args.text)
        print("Submitted keystrokes. Check show for the resulting state.")
    elif args.action == "interrupt":
        agent.interrupt()
        print("Sent Escape. Check show for the resulting state.")


if __name__ == "__main__":
    try:
        main()
    except (Refused, OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
