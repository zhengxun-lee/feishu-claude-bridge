"""One outstanding native CLI prompt per binding, with one-use card revisions."""

import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from .decisions import TIMEOUT, valid_edit, valid_questions
from .feishu import button, card


def nonce():
    return uuid.uuid4().hex


def snippet(edit):
    # Quote lines so indentation, tabs, trailing whitespace and empty lines are visible.
    def lines(prefix, text):
        return "\n".join(
            prefix + json.dumps(s, ensure_ascii=False) for s in text.split("\n")
        )

    return [
        edit["file_path"],
        "替换片段（引号内为原文）",
        lines("− ", edit["old_string"]),
        lines("+ ", edit["new_string"]) if edit["new_string"] else "+ 删除，无替换文本",
    ]


@dataclass
class Interaction:
    turn: str
    request: dict
    expires: float
    respond: Callable[[dict], None] | None
    revision: str = field(default_factory=nonce)
    uid: str = field(default_factory=nonce)
    mid: str = ""
    dirty: bool = True
    page: int = 0
    picks: list = field(default_factory=list)
    edit_choice: str = ""

    @property
    def demo(self):
        return self.respond is None

    @classmethod
    def example(cls, turn):
        request = {
            "questions": [
                {
                    "question": "示例应用默认使用哪种主题？",
                    "options": [
                        {"label": "浅色", "description": "适合日间阅读"},
                        {"label": "深色", "description": "适合夜间阅读"},
                        {"label": "跟随系统", "description": "随设备自动切换"},
                    ],
                }
            ]
        }
        return cls(turn, request, time.monotonic() + TIMEOUT, None, picks=[[]])

    def preview_demo_edit(self, reply):
        if not self.demo:
            raise ValueError("Only the offline example can simulate edits")
        selected = ("light", "dark", "system")[reply["picks"][0][0]]
        self.request = {
            "edit": {
                "file_path": "示例项目/settings.py",
                "old_string": "THEME = 'default'",
                "new_string": f"THEME = '{selected}'",
            }
        }
        self.page, self.picks = 0, []
        self.revision = nonce()
        self.dirty = True

    @classmethod
    def new(cls, event, grant, respond):
        if not grant.replies or not grant.control or not event.get("turn"):
            return None
        request = event.get("request")
        if not isinstance(request, dict):
            return None
        if (
            set(request) == {"questions"}
            and grant.questions
            and valid_questions(request["questions"])
        ):
            picks = [[] for _ in request["questions"]]
        elif (
            set(request) == {"edit"}
            and grant.review_edits
            and valid_edit(request["edit"])
        ):
            picks = []
        else:
            return None
        now = time.monotonic()
        started = event.get("monotonic")
        if not isinstance(started, (int, float)) or not now - TIMEOUT < started <= now:
            return None
        return cls(event["turn"], request, started + TIMEOUT, respond, picks=picks)

    @property
    def reason(self):
        return "input needed" if self.picks else "permission prompt"

    def ready(self, state):
        if self.demo:
            return (
                state[0] == "idle"
                and state[2] == self.turn
                and time.monotonic() < self.expires
            )
        return (
            state == ("waiting", self.reason, self.turn)
            and time.monotonic() < self.expires
        )

    def render(self, label):
        def action(text, op, **kwargs):
            return button(text, op, self.revision, **kwargs)

        if not self.picks:
            title = "审核编辑"
            lines = snippet(self.request["edit"])
            if self.edit_choice:
                title = "确认本次决定"
                decision = "允许这一次" if self.edit_choice == "allow" else "拒绝这一次"
                actions = [
                    action("确认" + decision, "decide"),
                    action("返回", "previous"),
                ]
            else:
                actions = [
                    action("允许一次", "pick", position=0),
                    action("拒绝", "pick", position=1),
                ]
        else:
            questions = self.request["questions"]
            if self.page == len(questions):
                title = "核对答案"
                lines = [
                    q["question"]
                    + "\n→ "
                    + "、".join(q["options"][i]["label"] for i in chosen)
                    for q, chosen in zip(questions, self.picks)
                ]
                actions = [action("确认回答", "decide"), action("返回", "previous")]
            else:
                q = questions[self.page]
                chosen = self.picks[self.page]
                multi = q.get("multiSelect")
                title = (
                    f"{'多选' if multi else '单选'} {self.page + 1}/{len(questions)}"
                )
                lines, actions = [q["question"]], []
                for i, option in enumerate(q["options"]):
                    desc = option.get("description")
                    lines.append(
                        f"{i + 1}. {option['label']}" + (f"\n{desc}" if desc else "")
                    )
                    caption = ("✓ " if i in chosen else "") + str(i + 1)
                    actions.append(action(caption, "pick", position=i))
                if self.page:
                    actions.append(action("上一题", "previous"))
                if multi and chosen:
                    actions.append(action("下一步", "advance"))
        remaining = max(0, int(self.expires - time.monotonic()))
        if self.demo:
            label = "交互演示"
            lines.insert(0, "模拟操作，不调用模型，不修改文件。")
            actions.append(action("结束演示", "desktop"))
        else:
            lines.append(f"本次更新时剩余 {remaining} 秒，也可在电脑处理。")
            actions.append(action("留给电脑", "desktop"))
        return card(f"{label} · {title}", lines, actions)

    def step(self, op, position):
        """Return None for an invalid transition, False for a preview, dict for delivery."""
        if op == "desktop":
            return {}
        if not self.picks:
            if op == "pick" and not self.edit_choice and position in (0, 1):
                self.edit_choice = ("allow", "deny")[position]
            elif op == "previous" and self.edit_choice:
                self.edit_choice = ""
            elif op == "decide" and self.edit_choice:
                return {"edit": self.edit_choice}
            else:
                return None
        elif op == "previous" and self.page > 0:
            self.page -= 1
        elif self.page == len(self.picks):
            return {"picks": self.picks} if op == "decide" else None
        else:
            q = self.request["questions"][self.page]
            chosen = self.picks[self.page]
            if op == "pick" and 0 <= position < len(q["options"]):
                if not q.get("multiSelect"):
                    chosen[:] = [position]
                    self.page += 1
                elif position in chosen:
                    chosen.remove(position)
                else:
                    chosen.append(position)
            elif op == "advance" and q.get("multiSelect") and chosen:
                self.page += 1
            else:
                return None
        self.revision = nonce()
        self.dirty = True
        return False
