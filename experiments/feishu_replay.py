"""Real Claude TUI + real Feishu SDK serialization. Both external APIs are simulated."""

import json
import threading
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

from bridge_v2.feishu import Transport, dispatcher
from bridge_v2.handoff import set_locked
from bridge_v2.local import Local, hook_config, share
from bridge_v2.runtime import Worker, listener

from .replay import (
    choose_demo_option,
    fixture,
    fixture_agent,
    local_input,
    ready,
    wait_for,
)

APP = "cli_demo"
OWNER = "ou_test"
CHAT = "oc_private"


class Phone:
    """Offline SDK boundary. No real credentials, network client or incoming webhook."""

    def __init__(self):
        self.api = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(message=self)))
        self.cards = {}
        self.sent = []
        self.updated = []
        self.handler = None

    def create(self, request):
        body = request.request_body
        mid = "om_" + uuid.uuid4().hex
        data = json.loads(body.content)
        if body.msg_type == "interactive":
            self.cards[mid] = data
        self.sent.append((body.receive_id, body.msg_type, data, body.uuid))
        return SimpleNamespace(
            success=lambda: True, data=SimpleNamespace(message_id=mid)
        )

    def patch(self, request):
        mid = request.message_id
        if mid not in self.cards:
            raise AssertionError("Unknown card")
        self.cards[mid] = json.loads(request.request_body.content)
        self.updated.append(mid)
        return SimpleNamespace(success=lambda: True)

    def receive(self, kind, event, app=APP, key=None):
        envelope = {
            "schema": "2.0",
            "header": {
                "app_id": app,
                "event_type": kind,
                "event_id": key or uuid.uuid4().hex,
            },
            "event": event,
        }
        return self.handler._do_without_validation(json.dumps(envelope).encode())

    def text(self, body, owner=OWNER, chat=CHAT, chat_type="p2p", app=APP, key=None):
        return self.receive(
            "im.message.receive_v1",
            {
                "sender": {"sender_type": "user", "sender_id": {"open_id": owner}},
                "message": {
                    "chat_type": chat_type,
                    "chat_id": chat,
                    "message_type": "text",
                    "message_id": key or uuid.uuid4().hex,
                    "content": json.dumps({"text": body}),
                },
            },
            app,
        )

    def button(self, op, label=""):
        for mid, card in reversed(list(self.cards.items())):
            for row in card["elements"]:
                for action in row.get("actions", []):
                    if (
                        action["tag"] == "button"
                        and action["value"]["op"] == op
                        and label in action["text"]["content"]
                    ):
                        return mid, action["value"]
        return None

    def picker(self):
        for mid, card in reversed(list(self.cards.items())):
            for row in card["elements"]:
                for action in row.get("actions", []):
                    if action["tag"] == "select_static":
                        return mid, action
        return None

    def choose(self, label):
        mid, picker = self.picker()
        selected = next(o for o in picker["options"] if label in o["text"]["content"])
        return self.click((mid, picker["value"]), option=selected["value"])

    def click(self, button, owner=OWNER, chat=CHAT, key=None, option=None):
        mid, value = button
        action = {"tag": "button", "value": value}
        if option is not None:
            action.update(tag="select_static", option=option)
        return self.receive(
            "card.action.trigger",
            {
                "operator": {"open_id": owner},
                "action": action,
                "context": {"open_chat_id": chat, "open_message_id": mid},
            },
            key=key,
        )

    def posts(self):
        return [
            data["zh_cn"]["content"][0][0]["text"]
            for _, kind, data, _ in self.sent
            if kind == "post"
        ]


def exercise(phone, first, second, server):
    def click(op, label=""):
        button = wait_for(lambda: phone.button(op, label), bool)
        phone.click(button)
        return button

    phone.text("/sessions")
    initial = click("select", "A")[0]
    wait_for(lambda: phone.button("refresh"), bool)
    local_input(first, "BRIDGE_LOCAL")
    try:
        wait_for(phone.posts, lambda out: "LOCAL_OK" in out)
    except TimeoutError:
        print(first.snapshot(), phone.cards)
        raise
    print("OK local Stop hook → SDK post", flush=True)
    click("takeover")
    wait_for(lambda: phone.button("release"), bool)
    phone.text("BRIDGE_REMOTE 手机续问")
    old = click("send")
    phone.click(old)
    wait_for(phone.posts, lambda out: "REMOTE_OK" in out)
    print("OK confirmed remote prompt and same context", flush=True)
    wait_for(lambda: phone.cards[initial], lambda c: "本轮结束 · 用时" in str(c))
    phone.text("BRIDGE_UNSENT")
    stale = wait_for(lambda: phone.button("send"), bool)
    set_locked(first.socket.parent, True)
    wait_for(lambda: phone.cards[initial], lambda c: "电脑已收回" in str(c))
    phone.click(stale)
    set_locked(first.socket.parent, False)
    wait_for(lambda: phone.button("takeover"), bool)
    local_input(first, "BRIDGE_RETURN")
    wait_for(phone.posts, lambda out: "LOCAL_AGAIN" in out)
    print(
        "OK desktop reclaim invalidates pending send, same context on return",
        flush=True,
    )
    local_input(first, "BRIDGE_ASK")
    wait_for(
        lambda: phone.cards[initial],
        lambda c: all(
            word in str(c) for word in ("等待回答问题", "最近请求 · 提问", "本轮已用")
        ),
    )
    if "BRIDGE_QUESTION" in str(phone.cards):
        raise AssertionError("Tool input exposed in the progress card")
    choice = wait_for(
        first.snapshot,
        lambda s: s.status == "waiting" and "BRIDGE_QUESTION" in s.screen,
    )
    choose_demo_option(first, choice)
    wait_for(phone.posts, lambda out: "CHOICE_OK" in out)
    print("OK timed progress → question → local answer → completion", flush=True)
    local_input(first, "BRIDGE_PAUSE")
    if not server.paused.wait(8):
        raise AssertionError(first.screen())
    wait_for(lambda: phone.cards[initial], lambda c: "执行中" in str(c))
    click("takeover")
    interrupt = wait_for(lambda: phone.button("interrupt"), bool)
    initial_card = phone.cards[initial]
    wait_for(
        lambda: phone.cards[initial],
        lambda c: c != initial_card and "本轮已用" in str(c),
        timeout=18,
    )
    phone.click(interrupt)
    wait_for(first.snapshot, lambda s: s.status == "idle")
    server.release.set()
    print("OK remote interrupt", flush=True)
    phone.text("/sessions")
    selection = click("select", "B")
    wait_for(lambda: phone.cards[selection[0]], lambda c: "只读" in str(c))
    phone.click(old)
    local_input(second, "BRIDGE_LOCAL")
    try:
        wait_for(phone.posts, lambda out: len(out) >= 5)
    except TimeoutError:
        print(second.snapshot(), phone.cards)
        raise
    if phone.posts() != [
        "LOCAL_OK",
        "REMOTE_OK",
        "LOCAL_AGAIN",
        "CHOICE_OK",
        "LOCAL_OK",
    ]:
        raise AssertionError(phone.posts())
    labels = [
        d["zh_cn"]["title"].split(" · ")[0]
        for _, kind, d, _ in phone.sent
        if kind == "post"
    ]
    if labels != ["A", "A", "A", "A", "B"]:
        raise AssertionError(labels)
    print("OK same directory, separate sessions, stale buttons rejected", flush=True)
    phone.text("/demo")
    wait_for(phone.picker, bool)
    phone.choose("模型对比")
    wait_for(phone.posts, lambda out: len(out) == 6 and "**结构** · Encoder" in out[-1])
    click("read", "查看全文")
    wait_for(phone.posts, lambda out: len(out) == 7 and "| 结构 |" in out[-1])
    print("OK read-only chapter and original table via SDK callbacks", flush=True)
    (second.socket.parent / "share.json").unlink()
    wait_for(lambda: phone.cards[selection[0]], lambda c: "已断开" in str(c))
    print("OK local revoke → disconnected card", flush=True)


def run():
    with fixture() as (env, project, server):
        agents = []
        for name in ("A", "B"):
            agent = fixture_agent(env, project, hook_config(replies=True))
            share(agent, name, APP, OWNER, replies=True, control=name == "A")
            ready(agent, project)
            wait_for(
                agent.snapshot, lambda s: s.status == "idle" and s.composer() == ""
            )
            agents.append(agent)
        with connected_phone(env) as phone:
            exercise(phone, *agents, server)


@contextmanager
def connected_phone(env):
    local = Local(env, APP, OWNER)
    phone = Phone()
    worker = Worker(local, Transport(phone.api))
    phone.handler = dispatcher(APP, OWNER, worker.submit)
    with listener(local.root) as sock:
        thread = threading.Thread(target=worker.run, args=(sock,), daemon=True)
        thread.start()
        try:
            yield phone
        finally:
            worker.stop.set()
            thread.join(8)


if __name__ == "__main__":
    run()
