import time
from unittest.mock import Mock

import pytest

from bridge_v2.__main__ import settings
from bridge_v2.feishu import Transport, dispatcher, posts
from bridge_v2.service import Bridge
from experiments.feishu_replay import APP, OWNER


def test_private_and_owned(rig):
    for args in ({"owner": "ou_bad"}, {"app": "cli_bad"}, {"chat_type": "group"}):
        rig.p.text("/sessions", **args)
    assert not rig.p.sent
    rig.p.text("/sessions")
    choose = rig.p.button("select", "A")
    rig.p.click(choose, owner="ou_bad")
    rig.p.click(choose, chat="oc_forwarded")
    rig.p.click(("om_other", choose[1]))
    assert rig.b.view is None


def test_read_only_no_content(rig):
    rig.bind("B")
    rig.p.text("hello")
    rig.b.notice(
        {"event": "Stop", "sid": rig.s.b.sid, "at": time.time(), "reply": "SECRET"}
    )
    rig.b.tick()
    assert not rig.p.posts()
    assert "DO NOT TRANSMIT" not in str(rig.p.sent) + str(rig.p.cards)
    assert not rig.p.button("send")
    rig.s.agent.send.assert_not_called()


def test_dedup_and_stale(rig):
    rig.bind()
    rig.p.text("hello")
    rig.s.agent.send.assert_not_called()
    submit = rig.p.button("send")
    rig.p.click(submit, key="key")
    rig.p.click(submit, key="key")
    rig.p.click(submit)
    rig.s.agent.send.assert_called_once()
    assert rig.s.agent.send.call_args.args == ("hello",)


def test_crash_does_not_replay(rig):
    rig.bind()
    rig.p.text("hello")
    btn = rig.p.button("send")
    rig.s.agent.send.side_effect = OSError()
    rig.p.click(btn, key="key")
    with rig.b.db:
        rig.b.db.execute("UPDATE receipt SET outcome='dispatching' WHERE id='key'")
    rig.b.close()
    service = Bridge(rig.s, Transport(rig.p.api))
    assert service.db.execute(
        "SELECT outcome FROM receipt WHERE id='key'"
    ).fetchone() == ("unknown",)
    rig.p.handler = dispatcher(APP, OWNER, service.handle)
    before = len(rig.p.sent)
    rig.p.click(btn, key="key")
    assert len(rig.p.sent) == before
    service.close()


@pytest.mark.parametrize(
    "change", ["turn", "busy", "expired", "revoke", "switch", "newdraft", "unbind"]
)
def test_invalidated_draft(rig, change):
    rig.bind()
    rig.p.text("hello")
    btn = rig.p.button("send")
    if change == "turn":
        rig.s.epoch = "2"
    elif change == "busy":
        rig.s.phase = "busy"
    elif change == "expired":
        rig.b.view.expires = 0
    elif change == "revoke":
        rig.s.grants.clear()
    elif change == "switch":
        rig.bind("B")
    elif change == "newdraft":
        rig.p.text("新消息")
    else:
        rig.p.text("/unbind")
    rig.p.click(btn)
    rig.s.agent.send.assert_not_called()


def test_turn_change_during_submit(rig):
    rig.bind()
    rig.p.text("hello")

    def race(text, guard):
        rig.s.epoch = "2"
        guard()

    rig.s.agent.send.side_effect = race
    rig.p.click(rig.p.button("send"))
    assert "不会自动重试" in str(rig.p.cards)


def test_interrupt_current_only(rig):
    rig.s.phase = "busy"
    rig.bind()
    btn = rig.p.button("interrupt")
    rig.s.epoch = "2"
    rig.p.click(btn)
    rig.s.agent.interrupt.assert_not_called()
    new = rig.p.button("interrupt")
    rig.p.click(new)
    rig.p.click(new)
    rig.s.agent.interrupt.assert_called_once()


def test_filter_and_retry_same_uuid(rig, monkeypatch):
    rig.bind()
    for sid, stamp in [
        (rig.s.a.sid, 0),
        (rig.s.b.sid, time.time()),
        (rig.s.a.sid, time.time()),
    ]:
        rig.b.notice({"sid": sid, "at": stamp, "event": "Stop", "reply": "# hello"})
    assert len(rig.b.pending) == 1
    create = Mock(side_effect=[TimeoutError(), "ok"])
    monkeypatch.setattr(rig.b.transport, "create", create)
    with pytest.raises(TimeoutError):
        rig.b.tick()
    rig.b.tick()
    assert create.call_count == 1
    rig.b.retry_at = 0
    rig.b.tick()
    assert create.call_args_list[0] == create.call_args_list[1]
    assert not rig.b.pending


def test_switch_drops_pending(rig):
    rig.bind()
    rig.b.notice(
        {"sid": rig.s.a.sid, "at": time.time(), "event": "Stop", "reply": "old"}
    )
    rig.bind("B")
    rig.b.tick()
    assert not rig.p.posts()


def test_card_sync_coalesces(rig):
    rig.bind(mobile=False)
    rig.b.tick()
    assert len(rig.p.updated) == 1
    rig.s.phase = "waiting"
    rig.b.tick()
    assert len(rig.p.updated) == 2
    assert "等待电脑端确认" in str(rig.p.cards)


def test_render():
    text = (
        "## 标题\n**重点**\n\n```python\n# comment\n" + ("print('示例')\n" * 50) + "```"
    )

    def bodies(limit):
        for post in posts("demo", text, limit):
            row = post["zh_cn"]["content"][0][0]
            assert row["tag"] == "md"
            yield row["text"]

    assert list(bodies(9000)) == [text]
    chunks = list(bodies(200))
    assert len(chunks) > 1
    assert all(c.count("```") == 2 for c in chunks)
    assert sum(c.count("print('示例')") for c in chunks) == 50


def test_config_fails_closed(tmp_path):
    env = {"FEISHU_APP_ID": APP, "FEISHU_APP_SECRET": "demo"}
    path = tmp_path / "config.yaml"
    with pytest.raises(ValueError):
        settings(env, path, True)
    env["FEISHU_OWNER_OPEN_ID"] = OWNER
    assert settings(env, path, True) == (APP, "demo", OWNER)
    del env["FEISHU_APP_SECRET"]
    with pytest.raises(ValueError):
        settings(env, path, True)


def test_forwarded_click_sends_nothing(rig):
    rig.bind()
    before = list(rig.p.sent)
    rig.p.click(rig.p.button("detach"), chat="other")
    assert rig.p.sent == before and rig.b.view


def test_duplicate_stop(rig):
    rig.bind()
    notice = {
        "event": "Stop",
        "turn": "alpha",
        "at": time.time(),
        "sid": rig.s.a.sid,
        "reply": "正文",
    }
    rig.b.notice(notice)
    rig.b.notice(notice)
    rig.b.tick()
    rig.b.tick()
    assert rig.p.posts() == ["正文"]


def test_failed_patch_is_retried(rig, monkeypatch):
    rig.bind()
    rig.s.phase = "busy"
    patch = Mock(side_effect=[TimeoutError(), None])
    monkeypatch.setattr(rig.b.transport, "patch", patch)
    with pytest.raises(TimeoutError):
        rig.b.tick()
    assert rig.b.view.dirty
    rig.b.retry_at = 0
    rig.b.tick()
    assert not rig.b.view.dirty
    assert patch.call_count == 2


def test_read_long_reply_through_sdk(rig):
    rig.bind()
    first = "# 说明\n\n## 原理\n\n" + "概述" * 950 + "\n\n"
    second = "## 示例\n\n```python\n# comment\nprint('ok')\n```"
    rig.b.notice(
        {
            "event": "Stop",
            "sid": rig.s.a.sid,
            "at": time.time(),
            "reply": first + second,
        }
    )
    rig.b.tick()
    assert not rig.p.posts()
    section = rig.p.button("read", "示例")
    assert "print(" not in str(rig.p.cards)
    rig.p.text("未确认的草稿")
    rig.p.click(section, key="read_once")
    rig.p.click(section, key="read_once")
    rig.b.tick()
    assert rig.p.posts() == [second]
    assert rig.b.view.draft == "未确认的草稿"
    rig.p.click(rig.p.button("read", "查看全文"))
    rig.b.tick()
    assert rig.p.posts() == [second, first + second]
    rig.s.agent.send.assert_not_called()


def test_demo_without_model_or_history(rig):
    rig.bind()
    rig.p.text("/demo")
    rig.b.tick()
    rig.p.choose("模型对比")
    rig.b.tick()
    assert "**结构** · Encoder" in rig.p.posts()[0]
    rig.p.click(rig.p.button("read", "查看全文"))
    rig.b.tick()
    assert "| 结构 |" in rig.p.posts()[1]
    assert not rig.b.view.draft
    rig.s.agent.send.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "expiry",
        "switch",
        "revoke",
        "forward",
        "wrong_token",
        "wrong_card",
        "invalid_index",
        "owner",
    ],
)
def test_read_bound_to_live_view_and_card(rig, case):
    rig.bind()
    rig.p.text("/demo")
    rig.b.tick()
    mid, picker = rig.p.picker()
    value = picker["value"]
    kwargs = {"option": "2"}
    if case == "expiry":
        rig.b.view.readings[mid].expires = 0
    elif case == "revoke":
        rig.s.grants.clear()
    elif case == "switch":
        rig.bind("A")
    elif case == "forward":
        kwargs["chat"] = "oc_another"
    elif case == "wrong_token":
        value = dict(value, token="bad")
    elif case == "wrong_card":
        mid = rig.b.view.card_id
    elif case == "invalid_index":
        kwargs["option"] = "99"
    elif case == "owner":
        kwargs["owner"] = "ou_another"
    rig.p.click((mid, value), **kwargs)
    rig.b.tick()
    assert not rig.p.posts() and not rig.b.pending
    rig.s.agent.send.assert_not_called()


def test_mobile_picker_first_section_skips_intro_and_full_keeps_it(rig):
    rig.bind()
    rig.p.text("/demo")
    rig.b.tick()
    mid, picker = rig.p.picker()
    actions = [
        a for row in rig.p.cards[mid]["elements"] for a in row.get("actions", [])
    ]
    assert [a["tag"] for a in actions] == ["select_static", "button"]
    assert [o["value"] for o in picker["options"]] == ["1", "2", "3", "4"]
    rig.p.choose("注意力公式")
    rig.b.tick()
    assert rig.p.posts()[0].startswith("## 1. 注意力公式")
    rig.p.choose("矩阵")
    rig.b.tick()
    assert r"\begin{bmatrix}" in rig.p.posts()[1]
    assert r"\begin{aligned}" in rig.p.posts()[1]
    rig.p.click(rig.p.button("read", "查看全文"))
    rig.b.tick()
    assert rig.p.posts()[2].startswith("# 手机阅读测试\n\n用注意力机制示例")
    rig.s.agent.send.assert_not_called()


def test_picker_rejects_invalid_values_and_control_actions(rig):
    rig.bind()
    rig.p.text("/demo")
    rig.b.tick()
    mid, picker = rig.p.picker()
    for bad in ["", "0", "-1", "1.0", "01", "１", "abc", "123456"]:
        rig.p.click((mid, picker["value"]), option=bad)
    rig.p.click((mid, dict(picker["value"], position=0)), option="1")
    rig.p.text("测试草稿")
    rig.p.click(rig.p.button("send"), option="1")
    rig.b.tick()
    assert rig.b.view.draft == "测试草稿"
    assert not rig.p.posts() and not rig.b.pending
    rig.s.agent.send.assert_not_called()


def progress_event(rig, name, **extra):
    rig.b.notice(
        {
            "event": name,
            "sid": rig.s.a.sid,
            "turn": rig.s.epoch,
            "at": time.time(),
            **extra,
        }
    )


def test_timer_coalesces_and_does_not_rotate_controls(rig, monkeypatch):
    now = 100.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    rig.bind()
    rig.s.phase = "busy"
    progress_event(rig, "UserPromptSubmit")
    rig.b.tick()
    interrupt = rig.p.button("interrupt")
    n = len(rig.p.updated)
    now += 9
    rig.b.tick()
    assert len(rig.p.updated) == n
    now += 1
    rig.b.tick()
    assert len(rig.p.updated) == n + 1
    assert "本轮已用 10 秒" in str(rig.p.cards)
    assert rig.p.button("interrupt") == interrupt
    rig.p.click(interrupt)
    rig.s.agent.interrupt.assert_called_once()


def test_waiting_and_terminal_progress_are_scoped_to_one_turn(rig, monkeypatch):
    now = 100.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    rig.bind()
    progress_event(rig, "UserPromptSubmit")
    rig.s.phase = "waiting"
    now += 1
    progress_event(rig, "PreToolUse", tool="Edit")
    progress_event(rig, "PreToolUse", tool="Read", monotonic=100.5)
    rig.b.tick()
    assert "最近请求 · 编辑文件" in str(rig.p.cards)
    assert "读取文件" not in str(rig.p.cards)
    now += 60
    progress_event(rig, "StopFailure")
    rig.s.phase = "idle"
    rig.b.tick()
    assert "本轮失败" in str(rig.p.cards) and "用时 1 分 1 秒" in str(rig.p.cards)
    n = len(rig.p.updated)
    now += 30
    rig.b.tick()
    assert len(rig.p.updated) == n
    rig.s.epoch = "2"
    rig.s.phase = "busy"
    progress_event(rig, "UserPromptSubmit")
    progress_event(rig, "StopFailure", turn="1")
    rig.b.tick()
    assert "本轮失败" not in str(rig.p.cards)
    assert "编辑文件" not in str(rig.p.cards)
    assert "本轮已用 不到 1 秒" in str(rig.p.cards)


def test_mid_turn_binding_never_fabricates_start_or_leaks_tool(rig):
    rig.s.phase = "busy"
    rig.bind("B")
    progress_event(rig, "PreToolUse", sid=rig.s.b.sid, tool="Bash")
    rig.b.tick()
    assert "已观察" in str(rig.p.cards)
    assert "最近请求" not in str(rig.p.cards)
    rig.s.phase = "idle"
    progress_event(rig, "Stop", sid=rig.s.b.sid)
    rig.b.tick()
    assert "本轮结束" in str(rig.p.cards)
    assert "用时" not in str(rig.p.cards)
    assert not rig.p.posts()
