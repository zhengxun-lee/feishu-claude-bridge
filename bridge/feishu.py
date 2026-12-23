"""The only Feishu-facing boundary for the bridge. SDK callbacks never wait for Claude."""

import json
import re
from dataclasses import dataclass

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    PatchMessageRequest,
    PatchMessageRequestBody,
)
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTriggerResponse,
)

from .reader import chunks


@dataclass(frozen=True)
class Incoming:
    chat: str
    key: str
    text: str = ""
    card: str = ""
    op: str = ""
    token: str = ""
    position: int = -1


def dispatcher(app, owner, submit):
    def message(data):
        event = data.event
        sender, msg = event.sender, event.message
        if (
            not data.header
            or data.header.app_id != app
            or not sender
            or sender.sender_type != "user"
            or not sender.sender_id
            or sender.sender_id.open_id != owner
            or not msg
            or msg.chat_type != "p2p"
            or not msg.chat_id
            or not msg.message_id
            or msg.message_type != "text"
        ):
            return
        try:
            text = json.loads(msg.content).get("text")
        except (TypeError, ValueError, AttributeError):
            return
        if isinstance(text, str) and text.strip():
            submit(Incoming(msg.chat_id, msg.message_id, text=text.strip()))

    def action(data):
        event = data.event
        header = data.header
        ctx = event.context
        value = event.action.value if event.action else None
        ok = False
        # A dropdown carries the selected index separately from its fixed value.
        # Only read-only pickers may use this path. In particular, 0 (full text)
        # requires the separate button and can never be selected by a blank option.
        if event.action and event.action.tag == "select_static":
            option = event.action.option
            if (
                isinstance(value, dict)
                and value.get("op") in ("read", "diff_file")
                and "position" not in value
                and isinstance(option, str)
                and re.fullmatch(r"[1-9][0-9]?", option)
            ):
                value = {**value, "position": int(option)}
            else:
                value = None
        if (
            header
            and header.app_id == app
            and header.event_id
            and event.operator
            and event.operator.open_id == owner
            and ctx
            and ctx.open_chat_id
            and ctx.open_message_id
            and isinstance(value, dict)
            and isinstance(value.get("token"), str)
            and value.get("op")
            in (
                "select",
                "refresh",
                "detach",
                "send",
                "interrupt",
                "takeover",
                "release",
                "diff",
                "diff_file",
                "diff_more",
                "diff_open",
                "diff_prev",
                "diff_next",
                "diff_refresh",
                "cancel",
                "read",
                "pick",
                "advance",
                "previous",
                "decide",
                "desktop",
            )
            and type(value.get("position", -1)) is int
        ):
            ok = submit(
                Incoming(
                    ctx.open_chat_id,
                    header.event_id,
                    card=ctx.open_message_id,
                    op=value["op"],
                    token=value["token"],
                    position=value.get("position", -1),
                )
            )
        progress = "正在打开正文" if ok and value["op"] == "read" else "正在核对会话"
        return P2CardActionTriggerResponse(
            {
                "toast": {
                    "type": "info" if ok else "error",
                    "content": progress if ok else "请求无效或队列已满",
                }
            }
        )

    return (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(message)
        .register_p2_card_action_trigger(action)
        .build()
    )


def button(label, op, token, **kwargs):
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": "primary" if op in ("select", "send") else "default",
        "value": {"op": op, "token": token, **kwargs},
    }


def card(title, lines, actions=()):
    elements = [
        {"tag": "div", "text": {"tag": "plain_text", "content": line}} for line in lines
    ]
    for offset in range(0, len(actions), 3):
        elements.append({"tag": "action", "actions": actions[offset : offset + 3]})
    return {
        "config": {
            "wide_screen_mode": True,
            "update_multi": True,
            "enable_forward": False,
        },
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": elements,
    }


def _short(text, length):
    return text if len(text) <= length else text[: length - 1] + "…"


def directory(label, outline, nonce):
    count = len(outline.sections)
    lines = [_short(outline.preview, 80)] if outline.preview else []
    title = label + " · " + _short(outline.title or "长回复", 26)
    body = card(title, lines)
    if count <= 3:
        actions = [
            button(_short(name, 18), "read", nonce, position=i)
            for i, (name, _) in enumerate(outline.sections, 1)
        ]
    else:
        # On narrow clients, action rows can stack every button vertically.
        actions = [
            {
                "tag": "select_static",
                "placeholder": {
                    "tag": "plain_text",
                    "content": f"选择章节（共 {count} 节）",
                },
                "value": {"op": "read", "token": nonce},
                "options": [
                    {
                        "text": {"tag": "plain_text", "content": _short(name, 36)},
                        "value": str(i),
                    }
                    for i, (name, _) in enumerate(outline.sections, 1)
                ],
            }
        ]
    body["elements"].append({"tag": "action", "actions": actions})
    body["elements"].append(
        {
            "tag": "action",
            "actions": [button("查看全文（原表格）", "read", nonce, position=0)],
        }
    )
    body["elements"].append(
        {
            "tag": "note",
            "elements": [{"tag": "plain_text", "content": "目录有效期 30 分钟"}],
        }
    )
    return body


def posts(label, text, limit=9000, *, mobile=True):
    parts = list(chunks(text, limit, mobile=mobile))
    for i, chunk in enumerate(parts, 1):
        yield {
            "zh_cn": {
                "title": f"{label} · {i}/{len(parts)}" if len(parts) > 1 else label,
                "content": [[{"tag": "md", "text": chunk}]],
            }
        }


class DeliveryError(RuntimeError):
    pass


class Transport:
    def __init__(self, client):
        self.messages = client.im.v1.message

    def create(self, chat, kind, body, uid):
        request = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat)
                .msg_type(kind)
                .uuid(uid)
                .content(json.dumps(body, ensure_ascii=False))
                .build()
            )
            .build()
        )
        response = self.messages.create(request)
        if not response.success() or not response.data or not response.data.message_id:
            raise DeliveryError(response.code)
        return response.data.message_id

    def patch(self, message_id, body):
        request = (
            PatchMessageRequest.builder()
            .message_id(message_id)
            .request_body(
                PatchMessageRequestBody.builder()
                .content(json.dumps(body, ensure_ascii=False))
                .build()
            )
            .build()
        )
        response = self.messages.patch(request)
        if not response.success():
            raise DeliveryError(response.code)
