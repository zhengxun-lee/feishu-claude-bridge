import fcntl
import json
import subprocess
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest

from bridge_v2.control import register, registry
from bridge_v2.session import ManagedSession, Refused, Snapshot
from experiments.replay import choose_demo_option


def prompt(draft="", status="idle"):
    return Snapshot(status, f"──────\n❯ {draft}\n──────\nfooter")


@pytest.fixture
def agent(tmp_path):
    return ManagedSession(
        tmp_path / "cc.sock",
        {"HOME": str(tmp_path), "SECRET": "hide-me"},
        str(uuid.uuid4()),
        "%0",
        125,
        Path("/claude"),
    )


def test_binding_only_has_identity(agent):
    data = registry(agent.env) / agent.session_id
    data.mkdir(mode=0o700)
    register(agent)
    assert set(json.loads((data / "binding.json").read_text())) == {
        "pid",
        "pane",
        "executable",
    }
    assert "hide-me" not in repr(agent)


@pytest.mark.parametrize(
    "text", ["", "a\nb", "a\x1b", "/exit", "!ls", " test", "x" * 46]
)
def test_reject_control_sequences(agent, text):
    with pytest.raises(Refused, match="single-line"):
        agent.send(text)


def test_process_lock(agent):
    with (agent.socket.parent / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(Refused, match="controller"):
            agent.send("hello")


def test_reject_pane_reuse(agent, monkeypatch):
    monkeypatch.setattr(ManagedSession, "tmux", Mock(return_value="%0 777 0 0"))
    with pytest.raises(Refused, match="Pane identity"):
        agent.send("hello")


def test_no_fallback_to_other_session_in_same_directory(agent, monkeypatch):
    rows = [
        {"kind": "interactive", "pid": agent.pid, "sessionId": "old", "cwd": "same"},
        {
            "kind": "interactive",
            "pid": 777,
            "sessionId": agent.session_id,
            "cwd": "same",
        },
    ]
    monkeypatch.setattr(ManagedSession, "verify", Mock())
    monkeypatch.setattr(
        subprocess, "run", Mock(return_value=Mock(stdout=json.dumps(rows)))
    )
    with pytest.raises(Refused, match="Session identity"):
        agent.snapshot()


@pytest.mark.parametrize(
    "state",
    [
        prompt("draft"),
        prompt(status="busy"),
        prompt(status="waiting"),
        Snapshot("idle", "unknown"),
    ],
)
def test_unsuitable_prompt_never_writes(agent, state, monkeypatch):
    tmux = Mock()
    monkeypatch.setattr(ManagedSession, "snapshot", Mock(return_value=state))
    monkeypatch.setattr(ManagedSession, "tmux", tmux)
    with pytest.raises(Refused):
        agent.send("hello")
    tmux.assert_not_called()


def test_racing_local_edit_blocks_enter(agent, monkeypatch):
    tmux = Mock()
    monkeypatch.setattr(ManagedSession, "verify", Mock())
    monkeypatch.setattr(
        ManagedSession, "snapshot", Mock(side_effect=[prompt(), prompt("hellolocal")])
    )
    monkeypatch.setattr(ManagedSession, "tmux", tmux)
    with pytest.raises(Refused, match="echo"):
        agent.send("hello")
    tmux.assert_called_once_with("send-keys", "-t", "%0", "-l", "--", "hello")


def test_old_question_cannot_answer_a_new_one(agent, monkeypatch):
    tmux = Mock()
    old = Snapshot("waiting", "BRIDGE_QUESTION\n❯ 1. Alpha", "input needed")
    new = Snapshot("waiting", "BRIDGE_QUESTION 2\n❯ 1. Alpha", "input needed")
    monkeypatch.setattr(ManagedSession, "snapshot", Mock(return_value=new))
    monkeypatch.setattr(ManagedSession, "tmux", tmux)
    with pytest.raises(Refused):
        choose_demo_option(agent, old)
    tmux.assert_not_called()


def test_bridge_settings_do_not_reach_cli():
    from bridge_v2.control import session_env

    env = {
        "FEISHU_APP_ID": "cli_demo",
        "FEISHU_OWNER_OPEN_ID": "ou_self",
        "FEISHU_APP_SECRET": "placeholder",
        "LANG": "C.UTF-8",
        "PATH": "/usr/bin",
    }
    assert session_env(env) == {"LANG": "C.UTF-8", "PATH": "/usr/bin"}
    assert "FEISHU_APP_SECRET" in env
