import json
from dataclasses import asdict

import pytest

from bridge_v2.handoff import set_locked
from bridge_v2.session import Snapshot


def local_folder(rig):
    folder = rig.s.root / rig.s.a.sid
    folder.mkdir()
    (folder / "share.json").write_text(json.dumps(asdict(rig.s.a)))
    return folder


def test_takeover_preserves_local_draft_and_uses_same_binding(rig):
    rig.bind(mobile=False)
    card = rig.b.view.card_id
    rig.p.text("手机指令")
    assert not rig.b.view.draft
    rig.s.agent.snapshot.return_value = Snapshot(
        "idle", "──────\n❯ PRIVATE\n──────\nfooter"
    )
    rig.p.click(rig.p.button("takeover"))
    assert not rig.b.view.mobile and "PRIVATE" not in str(rig.p.cards)
    rig.s.agent.snapshot.return_value = Snapshot("idle", "──────\n❯ \n──────\nfooter")
    rig.p.text("/takeover")
    assert rig.b.view.mobile and rig.b.view.card_id == card
    rig.p.text("手机指令")
    old = rig.p.button("send")
    rig.p.click(rig.p.button("release"))
    assert not rig.b.view.mobile and not rig.b.view.draft
    rig.p.click(rig.p.button("takeover"))
    rig.p.click(old)
    rig.s.agent.send.assert_not_called()


@pytest.mark.parametrize("case", ["timeout", "lock", "lock_unlock", "release"])
def test_release_invalidates_drafts(rig, case):
    folder = local_folder(rig)
    rig.bind()
    rig.p.text("手机指令")
    submit = rig.p.button("send")
    if case == "timeout":
        rig.b.view.lease = 1
    elif case == "release":
        rig.p.text("/release")
    else:
        set_locked(folder, True)
        if case == "lock_unlock":
            set_locked(folder, False)
    rig.p.click(submit)
    rig.b.tick()
    assert not rig.b.view.mobile and not rig.b.view.draft
    rig.s.agent.send.assert_not_called()
    if case == "lock":
        assert not rig.p.button("takeover")
        rig.bind(mobile=False)
        rig.p.text("/takeover")
        assert not rig.b.view.mobile
        set_locked(folder, False)
        rig.b.tick()
        assert not rig.b.view.mobile
    rig.p.click(rig.p.button("takeover"))
    assert rig.b.view.mobile


def test_local_reclaim_during_input_blocks_enter(rig):
    folder = local_folder(rig)
    rig.bind()
    rig.p.text("手机指令")

    def race(text, guard):
        set_locked(folder, True)
        guard()
        pytest.fail("reclaimed command reached Enter")

    rig.s.agent.send.side_effect = race
    rig.p.click(rig.p.button("send"))
    rig.b.tick()
    assert not rig.b.view.mobile


def test_busy_handoff_interrupt_invalidated_without_stopping_task(rig):
    rig.s.phase = "busy"
    rig.bind(mobile=False)
    assert not rig.p.button("interrupt")
    rig.p.click(rig.p.button("takeover"))
    stop = rig.p.button("interrupt")
    rig.p.click(rig.p.button("release"))
    rig.p.click(stop)
    assert rig.b.view.state[0] == "busy"
    rig.s.agent.interrupt.assert_not_called()
