import json
import uuid

from bridge_v2.hook import emit
from bridge_v2.local import hook_config
from bridge_v2.runtime import listener


def test_tool_hook_filters_before_socket(tmp_path):
    assert "PreToolUse" not in hook_config()["hooks"]
    assert "PreToolUse" in hook_config(replies=True)["hooks"]
    sid = str(uuid.uuid4())
    folder = tmp_path / sid
    folder.mkdir()
    share = folder / "share.json"
    share.write_text(json.dumps({"replies": True}))
    with listener(tmp_path) as sock:
        prompt = {
            "session_id": sid,
            "hook_event_name": "UserPromptSubmit",
            "prompt": "SECRET",
        }
        emit(prompt, tmp_path)
        payload = sock.recv(8192)
        assert b"SECRET" not in payload
        turn = json.loads(payload)["turn"]
        raw = {
            "session_id": sid,
            "hook_event_name": "PreToolUse",
            "tool_input": {"command": "SECRET", "path": "SECRET"},
        }
        for name, expected in [("Bash", "Bash"), ("mcp__SECRET__tool", "other")]:
            emit(dict(raw, tool_name=name), tmp_path)
            payload = sock.recv(8192)
            assert b"SECRET" not in payload
            event = json.loads(payload)
            assert event["turn"] == turn
            assert event["tool"] == expected
        share.write_text(json.dumps({"replies": False}))
        emit(dict(raw, tool_name="Bash"), tmp_path)
        emit(
            dict(prompt, hook_event_name="Stop", last_assistant_message="SECRET"),
            tmp_path,
        )
        payload = sock.recv(8192)
        assert json.loads(payload)["event"] == "Stop" and b"SECRET" not in payload
