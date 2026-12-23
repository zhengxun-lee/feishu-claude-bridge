import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import Mock

import pytest

from bridge_v2.decisions import hook_output, proposal
from bridge_v2.hook import emit
from bridge_v2.local import hook_config
from bridge_v2.runtime import listener

QUESTION = {
    "question": "选一个框架",
    "options": [
        {"label": "Vue", "description": "A"},
        {"label": "React", "description": "B"},
    ],
}
EDIT = {"file_path": "/demo/sample.py", "old_string": "a\n", "new_string": "b\n"}
FLAGS = {"questions": True, "review_edits": True, "control": True, "replies": True}


def offer(rig, request=None):
    results = []
    rig.b.offer(
        {
            "sid": rig.s.a.sid,
            "at": time.time(),
            "turn": rig.s.epoch,
            "monotonic": time.monotonic(),
            "request": request or {"questions": [QUESTION]},
        },
        results.append,
    )
    rig.b.tick()
    return results


@pytest.fixture
def active(rig):
    rig.s.a = replace(rig.s.a, questions=True, review_edits=True)
    rig.s.grants[0] = rig.s.a
    rig.s.phase = "waiting"
    rig.s.reason = "input needed"
    rig.bind()
    return rig


def test_multiple_pages_and_revisions(active):
    r = active
    q = dict(QUESTION, multiSelect=True, question="再选多个")
    request = {"questions": [QUESTION, q]}
    out = offer(r, request)
    first = r.p.button("pick", "1")
    mid, value = first
    for kwargs in [{"owner": "foreign"}, {"chat": "foreign"}]:
        r.p.click(first, **kwargs)
    r.p.click(("other", value))
    for change in (
        {"token": "bad"},
        {"op": "decide"},
        {"position": -1},
        {"position": 2},
    ):
        r.p.click((mid, {**value, **change}))
    assert first == r.p.button("pick", "1") and not out
    r.p.click(first)
    r.p.click(first)
    assert not r.p.button("advance")
    r.p.click(r.p.button("pick", "1"))
    r.p.click(r.p.button("pick", "2"))
    r.p.click(r.p.button("advance"))
    old = r.p.button("decide")
    r.p.click(r.p.button("previous"))
    r.p.click(old)
    assert not out
    r.p.click(r.p.button("advance"))
    btn = r.p.button("decide")
    r.p.click(btn, key="same")
    r.p.click(btn, key="same")
    r.p.click(btn)
    assert out == [{"picks": [[0], [0, 1]]}]
    result = hook_output(request, out[0])["hookSpecificOutput"]["decision"]
    assert result["updatedInput"]["answers"] == {
        "选一个框架": "Vue",
        "再选多个": "Vue, React",
    }
    r.s.agent.send.assert_not_called()


@pytest.mark.parametrize(
    "cause", ["expire", "revoke", "turn", "switch", "desktop", "reason", "local", "new"]
)
def test_stale_decision_never_reaches_hook(active, cause):
    r = active
    out = offer(r)
    r.p.click(r.p.button("pick", "1"))
    btn = r.p.button("decide")
    if cause == "expire":
        r.b.view.interaction.expires = 0
    elif cause == "revoke":
        r.s.grants.clear()
    elif cause == "turn":
        r.s.epoch = "2"
    elif cause == "switch":
        r.bind("B")
    elif cause == "desktop":
        r.p.click(r.p.button("desktop"))
    elif cause == "reason":
        r.s.reason = "permission prompt"
    elif cause == "local":
        r.s.phase = "idle"
    elif cause == "new":
        current = offer(r)
    r.p.click(btn)
    assert out == [{}]
    if cause == "new":
        assert not current and not r.p.button("decide")


def test_interaction_without_opt_in_is_local(rig):
    assert "PermissionRequest" not in hook_config(replies=True)["hooks"]
    rig.bind()
    assert offer(rig) == [{}]
    assert offer(rig, {"edit": EDIT}) == [{}]
    assert not rig.p.button("pick")


def test_edit_needs_matching_prompt_and_confirmation(active):
    r = active
    out = offer(r, {"edit": EDIT})
    assert not r.p.button("pick")
    r.s.reason = "permission prompt"
    r.b.tick()
    pick = r.p.button("pick", "允许")
    assert EDIT["file_path"] in str(r.p.cards[pick[0]])
    r.p.click(pick)
    yes = r.p.button("decide")
    assert not out
    r.p.click(r.p.button("previous"))
    r.p.click(r.p.button("pick", "拒绝"))
    r.p.click(yes)
    assert not out
    r.p.click(r.p.button("decide"))
    assert out == [{"edit": "deny"}]


def test_no_retry_after_socket_error(active):
    offer(active)
    lost = Mock(side_effect=ConnectionRefusedError())
    active.b.view.interaction.respond = lost
    active.p.click(active.p.button("pick", "1"))
    confirm = active.p.button("decide")
    active.p.click(confirm)
    active.p.click(confirm)
    lost.assert_called_once()
    assert active.b.view.interaction is None


@pytest.mark.parametrize("bad", [[], [[-1]], [[1, 0]], [[False]], [["0"]], [[2]]])
def test_reject_invalid_indexes(bad):
    assert hook_output({"questions": [QUESTION]}, {"picks": bad}) is None


def test_request_filter(tmp_path):
    file = tmp_path / "ok"
    file.write_text("a\n")
    link = tmp_path / "shortcut"
    link.symlink_to(file)
    raw = {
        "hook_event_name": "PermissionRequest",
        "tool_name": "Edit",
        "cwd": str(tmp_path),
        "tool_input": dict(EDIT, file_path=str(file)),
    }
    assert proposal(raw, FLAGS) == {"edit": raw["tool_input"]}
    for change in (
        {"agent_id": "sub"},
        {"mcp_server": {}},
        {"tool_name": "Bash"},
        {"cwd": str(tmp_path / "subdir")},
        {"hook_event_name": "PreToolUse"},
    ):
        assert proposal({**raw, **change}, FLAGS) is None
    for change in (
        {"replace_all": True},
        {"new_string": "a" * 2500},
        {"file_path": str(link)},
        {"extra": True},
        {"old_string": ""},
        {"new_string": "\u202etext"},
    ):
        assert (
            proposal(dict(raw, tool_input={**raw["tool_input"], **change}), FLAGS)
            is None
        )


@pytest.mark.parametrize("race", ["none", "revoke", "changed", "turn", "reclaim"])
def test_real_socket_grant_rechecked_after_receive(tmp_path, race):
    sid = str(uuid.uuid4())
    folder = tmp_path / sid
    folder.mkdir()
    file = tmp_path / "ok"
    file.write_text("a\n")
    (folder / "turn").write_text("t1")
    (folder / "share.json").write_text(json.dumps(FLAGS))
    raw = {
        "session_id": sid,
        "hook_event_name": "PermissionRequest",
        "tool_name": "Edit",
        "cwd": str(tmp_path),
        "tool_input": dict(EDIT, file_path=str(file)),
    }
    with listener(tmp_path) as sock, ThreadPoolExecutor(max_workers=1) as pool:
        sock.settimeout(2)
        future = pool.submit(emit, raw, tmp_path)
        data, peer = sock.recvfrom(8192)
        assert json.loads(data)["turn"] == "t1"
        assert json.loads(data)["request"]["edit"]["file_path"] == "ok"
        assert str(tmp_path).encode() not in data
        if race == "revoke":
            (folder / "share.json").write_text("{}")
        if race == "changed":
            file.write_text("modified")
        if race == "turn":
            (folder / "turn").write_text("t2")
        if race == "reclaim":
            (folder / "control.policy").write_text("locked-" + uuid.uuid4().hex)
        sock.sendto(b'{"edit":"allow"}', peer)
        result = future.result(timeout=2)
        if race == "none":
            assert result["hookSpecificOutput"]["decision"] == {"behavior": "allow"}
        else:
            assert result is None


@pytest.mark.parametrize(
    "decision,result", [("允许一次", "模拟允许一次"), ("拒绝", "模拟拒绝")]
)
def test_demo_is_local_to_card_and_never_submits(rig, decision, result):
    rig.bind()
    rig.p.text("/互动演示")
    mid, _ = rig.p.button("pick", "2")
    assert "不修改文件" in str(rig.p.cards[mid])
    rig.p.click(rig.p.button("pick", "2"))
    answer = rig.p.button("decide")
    rig.p.click(answer)
    assert "dark" in str(rig.p.cards[mid])
    rig.p.click(rig.p.button("pick", decision))
    rig.p.click(answer)
    assert rig.b.view.interaction.demo
    rig.p.click(rig.p.button("decide"))
    assert result in str(rig.p.cards[mid]) and not rig.b.view.interaction
    assert not rig.s.agent.mock_calls
    assert not rig.b.db.execute(
        "select count(*) from receipt where outcome='submitted'"
    ).fetchone()[0]


def test_demo_cannot_replace_a_live_prompt_or_draft(active):
    r = active
    out = offer(r)
    current = r.p.button("pick", "1")
    r.p.text("/互动演示")
    assert not out and r.p.button("pick", "1") == current
    r.p.click(r.p.button("desktop"))
    r.s.phase = "idle"
    r.p.text("待确认")
    r.p.text("/互动演示")
    assert r.b.view.draft == "待确认" and not r.b.view.interaction


def test_clock_adjustment_cannot_drop_or_revive_request(active):
    view = active.b.view
    event = {
        "sid": view.grant.sid,
        "turn": active.s.epoch,
        "at": view.since + 60,
        "monotonic": view.bound_at - 0.01,
        "request": {"questions": [QUESTION]},
    }
    results = []
    active.b.offer(event, results.append)
    assert results == [{}] and not view.interaction
    event.update(at=view.since - 60, monotonic=time.monotonic())
    active.b.offer(event, results.append)
    active.b.tick()
    assert active.p.button("pick") and len(results) == 1


def test_pending_question_is_visible_only_after_takeover(active):
    r = active
    r.p.click(r.p.button("release"))
    out = offer(r)
    assert not r.p.button("pick")
    r.p.click(r.p.button("takeover"))
    r.p.click(r.p.button("pick", "2"))
    confirm = r.p.button("decide")
    r.p.click(r.p.button("release"))
    r.p.click(r.p.button("takeover"))
    r.p.click(confirm)
    assert out == [{}] and r.b.view.interaction is None
