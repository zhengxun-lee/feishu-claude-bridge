"""Per-session Claude Code hook. No SDK imports or outbound network requests."""

import json
import os
import socket
import sys
import time
import uuid
from pathlib import Path

# Run as a standalone script with no SDK dependency in the CLI process.
if __package__:
    from .decisions import TIMEOUT, hook_output, proposal
    from .handoff import policy
    from .progress import TOOLS
else:
    from decisions import TIMEOUT, hook_output, proposal
    from handoff import policy
    from progress import TOOLS

MAX_REPLY_BYTES = 96 * 1024


def emit(raw, root):
    if raw.get("agent_id"):
        return
    sid = str(uuid.UUID(raw["session_id"]))
    name = raw["hook_event_name"]
    if name not in (
        "UserPromptSubmit",
        "PreToolUse",
        "PermissionRequest",
        "Stop",
        "StopFailure",
    ):
        return
    folder = root / sid
    grant = json.loads((folder / "share.json").read_text())
    # A turn change must invalidate old controls even when the bot is offline.
    turn_file = folder / "turn"
    if name == "UserPromptSubmit":
        new = folder / f".turn-{os.getpid()}"
        new.write_text(uuid.uuid4().hex)
        new.replace(turn_file)
    turn = turn_file.read_text() if turn_file.exists() else ""
    data = {"sid": sid, "event": name, "turn": turn, "at": time.time()}
    data["monotonic"] = time.monotonic()
    if name == "PermissionRequest":
        request = proposal(raw, grant)
        if turn and request:
            return decide(root, folder, data, grant, raw, request)
        return
    if name == "PreToolUse":
        if not grant["replies"] or not turn:
            return
        # Never forward commands, paths, MCP identifiers or tool input.
        tool = raw.get("tool_name")
        data["tool"] = tool if tool in TOOLS else "other"
    if name == "Stop" and grant["replies"]:
        text = raw.get("last_assistant_message")
        if isinstance(text, str) and len(text.encode()) <= MAX_REPLY_BYTES:
            data["reply"] = text
        else:
            data["unavailable"] = True
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.settimeout(0.1)
        client.sendto(
            json.dumps(data, ensure_ascii=False).encode(), str(root / "notify.sock")
        )


def _version(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def decide(root, folder, data, grant, raw, request):
    # Each tool call owns one connected socket. The bridge receives its return
    # address from the kernel, never from a field in the request.
    target = Path(request["edit"]["file_path"]) if "edit" in request else None
    original = _version(target) if target else None
    generation = policy(folder)
    if generation.startswith("locked"):
        return None
    data["policy"] = generation
    # Keep the absolute path only here for revalidation after approval.
    if target:
        relative = target.relative_to(Path(raw["cwd"]).resolve(strict=True))
        data["request"] = {"edit": {**request["edit"], "file_path": str(relative)}}
    else:
        data["request"] = request
    deadline = data["monotonic"] + TIMEOUT
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.settimeout(0.2)
        client.bind(b"\0fc-" + uuid.uuid4().hex.encode())
        client.connect(str(root / "notify.sock"))
        client.send(json.dumps(data, ensure_ascii=False).encode())
        client.settimeout(TIMEOUT)
        reply = json.loads(client.recv(1024))
    if (
        not reply
        or time.monotonic() >= deadline
        or json.loads((folder / "share.json").read_text()) != grant
        or (folder / "turn").read_text() != data["turn"]
        or policy(folder) != generation
        or proposal(raw, grant) != request
        or (target and _version(target) != original)
    ):
        return None
    return hook_output(request, reply)


if __name__ == "__main__":
    try:
        output = emit(
            json.load(sys.stdin), Path.home() / ".cache" / "feishu-bridge-lab"
        )
        if output:
            print(json.dumps(output))
    except (KeyError, ValueError, TypeError, OSError):
        # A stopped bridge must not block local coding.
        pass
