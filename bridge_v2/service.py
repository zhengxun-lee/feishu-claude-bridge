"""Single-writer state machine for one owner's Feishu private chat."""

import logging
import sqlite3
import subprocess
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import review as git_review
from .feishu import button, card, directory, posts
from .handoff import policy
from .interaction import Interaction
from .local import Grant
from .progress import ACTIVE, Progress
from .reader import Outline, outline
from .session import Refused, valid_prompt

LEASE_SECONDS = 15 * 60
LOG = logging.getLogger(__name__)
LOCAL_ERRORS = (
    OSError,
    ValueError,
    Refused,
    subprocess.SubprocessError,
    KeyError,
    TypeError,
)
STATES = {
    "idle": "等待指令",
    "busy": "执行中",
    "waiting": "等待电脑端确认",
    "unknown": "状态暂不可用",
}
WAITING = {
    "input needed": "等待回答问题",
    "permission prompt": "等待权限确认",
    "sandbox request": "等待沙箱确认",
}


def token():
    return uuid.uuid4().hex


@dataclass
class Pending:
    body: dict
    guide: Outline | None = None
    uid: str = field(default_factory=token)
    expires: float = field(default_factory=lambda: time.monotonic() + 180)


@dataclass
class Reading:
    nonce: str
    guide: Outline
    expires: float = field(default_factory=lambda: time.monotonic() + 1800)


@dataclass
class View:
    grant: Grant
    chat: str
    card_id: str
    since: float = field(default_factory=time.time)
    bound_at: float = field(default_factory=lambda: time.monotonic())
    revision: str = field(default_factory=token)
    state: tuple = ()
    generation: str = "open"
    lease: float = 0
    draft: str = ""
    expires: float = 0
    note: str = ""
    dirty: bool = True
    interaction: Interaction | None = None
    review: git_review.Review | None = None
    progress: Progress | None = None
    progress_at: float = 0
    readings: dict[str, Reading] = field(default_factory=dict)
    posted_turns: deque = field(default_factory=lambda: deque(maxlen=128))

    @property
    def available(self):
        return self.grant.control and not self.generation.startswith("locked")

    @property
    def mobile(self):
        return self.available and time.monotonic() < self.lease

    def accepts(self, event):
        if event.get("sid") != self.grant.sid:
            return False
        # The CLI hook and controller share the same host monotonic clock.
        # Wall clock corrections must not drop new requests or revive old ones.
        if "monotonic" in event:
            return self.bound_at <= event["monotonic"] <= time.monotonic()
        return event.get("at", 0) >= self.since

    def change(self, note=""):
        self.revision = token()
        self.draft = ""
        self.expires = 0
        self.note = note
        self.dirty = True

    def observe_progress(self):
        phase, _, turn = self.state
        if phase == "unknown":
            return
        now = time.monotonic()
        if self.progress and self.progress.turn != turn:
            self.progress = None
        if phase in ACTIVE:
            if not self.progress:
                self.progress = Progress(turn, now)
            # A timer refresh must not invalidate the current interrupt button.
            if self.progress.end is None and now - self.progress_at >= 10:
                self.dirty = True

    def render(self):
        phase, reason, _ = self.state
        mode = "手机操作" if self.mobile else "电脑操作"
        if not self.available:
            mode = "电脑已收回" if self.grant.control else "只读"
        output = (
            "同步新回复"
            if self.grant.replies
            else ("按需查变更" if self.grant.diff_root else "仅状态")
        )
        lines = [f"{WAITING.get(reason, STATES[phase])} · {mode} · {output}"]
        actions = []
        if self.progress:
            line = self.progress.line(phase, time.monotonic())
            if line:
                lines.append(line)
        if self.note:
            lines.append(self.note)
        if self.mobile:
            actions.append(button("交还电脑", "release", self.revision))
        elif self.available and phase != "unknown":
            actions.append(button("手机接管", "takeover", self.revision))
        if self.draft:
            lines.append(f"确认提交以下内容？\n{self.draft}")
            actions.extend(
                [
                    button("确认发送", "send", self.revision),
                    button("放弃", "cancel", self.revision),
                ]
            )
        elif self.mobile and phase == "idle":
            lines.append("发一条短消息预览，确认后才会提交至电脑。")
        elif self.mobile and phase == "busy" and self.state[2]:
            actions.append(button("中断本轮", "interrupt", self.revision))
        if phase == "waiting":
            if (
                self.interaction
                and self.interaction.ready(self.state)
                and self.available
            ):
                lines.append(
                    "可在本次交互卡片或电脑端处理。"
                    if self.mobile
                    else "接管后可以处理当前请求。"
                )
            else:
                lines.append("请在电脑端处理。")
        if self.grant.diff_root:
            actions.append(button("查看变更", "diff", self.revision))
        actions.extend(
            [
                button("刷新", "refresh", self.revision),
                button("断开", "detach", self.revision),
            ]
        )
        return card(f"{self.grant.label} · {self.grant.sid[:8]}", lines, actions)


class Bridge:
    def __init__(self, local, transport):
        self.local, self.transport = local, transport
        self.db = sqlite3.connect(local.root / "events.sqlite")
        self.db.execute("PRAGMA journal_mode=WAL")
        with self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS receipt (id TEXT PRIMARY KEY, at REAL, outcome TEXT)"
            )
            self.db.execute(
                "UPDATE receipt SET outcome='unknown' WHERE outcome='dispatching'"
            )
            self.db.execute("DELETE FROM receipt WHERE at<?", (time.time() - 86400,))
        self.menu = None
        self.view = None
        self.pending = deque(maxlen=64)
        self.retry_at = 0
        self.failures = 0

    def close(self):
        self.finish_interaction({}, "桥接已停止", patch=False)
        self.db.close()

    def say(self, chat, text):
        self.transport.create(chat, "text", {"text": text}, token())

    def handle(self, request):
        # Store no prompt or model content. Commit before dispatch, never retype on retry.
        with self.db:
            inserted = self.db.execute(
                "INSERT OR IGNORE INTO receipt VALUES (?,?,?)",
                (request.key, time.time(), "dispatching"),
            ).rowcount
        if not inserted:
            return
        outcome = "unknown"
        try:
            outcome = self.route(request) or "processed"
        except Refused:
            outcome = "refused"
            self.say(
                request.chat,
                "请求已过期或目标不可用，请重新发送 /sessions 或 /status。",
            )
        finally:
            with self.db:
                self.db.execute(
                    "UPDATE receipt SET outcome=? WHERE id=?", (outcome, request.key)
                )

    def route(self, r):
        if r.op in ("pick", "advance", "previous", "decide", "desktop"):
            return self.interact(r)
        if r.op == "read":
            return self.open_section(r)
        if r.op.startswith("diff_"):
            return self.review_action(r)
        # A forwarded callback may name a different chat. Never reply there.
        if r.op:
            source = self.menu[:2] if r.op == "select" and self.menu else None
            if r.op != "select" and self.view:
                source = (self.view.chat, self.view.card_id)
            if source != (r.chat, r.card):
                return "refused"
        if r.op == "select":
            if not self.menu:
                raise Refused()
            chat, mid, nonce, options, expires = self.menu
            if (
                (chat, mid, nonce) != (r.chat, r.card, r.token)
                or time.monotonic() > expires
                or not 0 <= r.position < len(options)
            ):
                raise Refused()
            grant = options[r.position]
            state = self.read(grant)
            self.menu = None
            self.detach()
            self.view = View(
                grant, chat, mid, state=state, generation=self.generation(grant)
            )
            self.view.observe_progress()
            self.publish()
            return
        if r.text == "/sessions":
            grants = self.local.discover()[:9]
            if not grants:
                self.say(
                    r.chat,
                    "没有在线的共享会话，请在电脑端运行 python -m bridge_v2 start。",
                )
                return
            nonce = token()
            actions = [
                button(f"{g.label} · {g.sid[:8]}", "select", nonce, position=i)
                for i, g in enumerate(grants)
            ]
            body = card(
                "选择 Claude Code 会话",
                ["仅显示电脑已共享的会话。选择后会切换当前连接。"],
                actions,
            )
            mid = self.transport.create(r.chat, "interactive", body, token())
            self.menu = (r.chat, mid, nonce, grants, time.monotonic() + 120)
            return
        v = self.view
        if not v or r.chat != v.chat:
            self.say(r.chat, "发送 /sessions 选择电脑上的共享会话。")
            return
        if r.op and (r.card != v.card_id or r.token != v.revision):
            raise Refused()
        if r.op == "detach" or r.text == "/unbind":
            self.detach()
            return
        if not self.sync():
            return
        if r.op and r.token != v.revision:
            self.publish()
            raise Refused()
        if r.op == "diff" or r.text in ("/diff", "/变更演示"):
            demo = r.text == "/变更演示"
            if not demo and not v.grant.diff_root:
                self.say(v.chat, "当前会话没有开启 --diff。可发送 /变更演示 试用示例。")
                return
            return self.open_review(v, demo)
        if r.op == "takeover" or r.text == "/takeover":
            return self.takeover(v)
        if r.op == "release" or r.text == "/release":
            if not v.mobile:
                return "refused"
            self.release(v, "已交还电脑，继续同步此会话。")
            self.publish()
            return
        if r.op == "refresh" or r.text == "/status":
            v.dirty = True
            if r.text == "/status":
                v.change()
                v.card_id = self.transport.create(
                    v.chat, "interactive", v.render(), token()
                )
                v.dirty = False
                v.progress_at = time.monotonic()
            else:
                self.publish()
            return
        if r.text == "/互动演示":
            if v.state[0] != "idle" or v.interaction or v.draft:
                self.say(v.chat, "请等会话空闲、当前操作结束后再试。")
                return
            v.interaction = Interaction.example(v.state[2])
            self.publish()
            return
        if r.text == "/demo":
            if not v.grant.replies:
                self.say(v.chat, "此会话未开启正文同步。")
                return
            self.enqueue(Path(__file__).with_name("demo.md").read_text(), demo=True)
            return
        if v.interaction and v.interaction.demo and r.text:
            self.say(v.chat, "请先完成或结束交互演示。")
            return
        if not v.mobile:
            self.say(
                v.chat,
                "请先点「手机接管」或发送 /takeover。"
                if v.available
                else "此会话目前仅可查看。",
            )
            return
        if r.op == "cancel":
            v.change("已放弃草稿。")
        elif r.op in ("send", "interrupt"):
            return self.write(v, r.op)
        elif r.text and v.state[0] == "idle":
            if not valid_prompt(r.text):
                self.say(
                    v.chat,
                    "请输入最多 45 个字符的单行普通文本，不支持终端命令或控制字符。",
                )
                return
            v.change()
            v.lease = time.monotonic() + LEASE_SECONDS
            v.draft = r.text
            v.expires = time.monotonic() + 60
        else:
            self.say(v.chat, "当前无法提交，请在会话空闲后重试。")
            return
        self.publish()

    def open_review(self, v, demo, mid=""):
        if v.state[0] == "unknown":
            return "refused"
        try:
            index = git_review.example() if demo else git_review.snapshot(v.grant)
        except git_review.ReviewError as error:
            self.say(v.chat, str(error))
            return "refused"
        except (OSError, ValueError, subprocess.SubprocessError):
            self.say(v.chat, "无法生成变更列表，请在电脑端查看。")
            return "refused"
        self.local.connect(v.grant)
        if mid:
            previous = v.review
            if (
                previous
                and previous.demo == demo
                and previous.expires > time.monotonic()
            ):
                index.inherit(previous)
            index.mid = mid
            self.update_review(v, index)
        else:
            body = index.render(v.grant.label)
            index.mid = self.transport.create(v.chat, "interactive", body, token())
            v.review = index

    def update_review(self, v, index):
        # A successful post must not be repeated if the card update fails.
        v.review = index
        index.dirty = True
        self.transport.patch(index.mid, index.render(v.grant.label))
        index.dirty = False

    def review_action(self, r):
        v = self.view
        index = v.review if v else None
        if (
            not index
            or (r.chat, r.card, r.token) != (v.chat, index.mid, index.revision)
            or not (index.demo or v.grant.diff_root)
            or not self.sync()
            or v.state[0] == "unknown"
        ):
            return "refused"
        if r.op == "diff_refresh":
            return self.open_review(v, index.demo, index.mid)
        if time.monotonic() >= index.expires:
            self.say(v.chat, "列表已过期，请点「刷新变更」。")
            return "refused"
        updated = replace(index, revision=token())
        pages = index.pages
        visible = pages[index.page]
        if r.op in ("diff_next", "diff_prev"):
            updated.page += 1 if r.op == "diff_next" else -1
            if not 0 <= updated.page < len(pages):
                return "refused"
            updated.selected, updated.part, updated.parts = -1, 0, 0
        else:
            if r.op == "diff_file" and 1 <= r.position <= len(visible):
                selected = visible[r.position - 1]
            elif r.op == "diff_open":
                selected = index.next_item()
            elif r.op == "diff_more" and index.part < index.parts:
                selected = index.selected
            else:
                return "refused"
            if selected not in visible:
                return "refused"
            if r.op == "diff_more":
                part = index.part
            else:
                sent, total = index.progress.get(index.changes[selected], (0, 0))
                part = sent if sent < total else 0
            try:
                parts = index.detail(v.grant, selected)
            except git_review.ReviewError as error:
                self.say(v.chat, str(error))
                return "refused"
            except (OSError, ValueError, subprocess.SubprocessError):
                self.say(v.chat, "无法读取这项变更，请在电脑端核对。")
                return "refused"
            self.local.connect(v.grant)
            if time.monotonic() >= index.expires or not 0 <= part < len(parts):
                return "refused"
            self.transport.create(v.chat, "post", parts[part], token())
            updated.record(selected, part, len(parts))
        self.update_review(v, updated)

    def generation(self, grant):
        return policy(self.local.root / grant.sid) if grant.control else "locked"

    def owns(self, v):
        return v.mobile and self.generation(v.grant) == v.generation

    def release(self, v, note):
        v.lease = 0
        v.change(note)
        if v.interaction and not v.interaction.demo:
            self.finish_interaction({}, "已交还电脑")

    def takeover(self, v):
        if not v.available or v.mobile or v.state[0] == "unknown":
            raise Refused()
        if v.state[0] == "idle":
            snap = self.local.connect(v.grant).snapshot()
            if snap.status != "idle" or snap.composer() != "":
                v.change("电脑端有草稿或输入状态不明确。请在电脑端处理后重试。")
                self.publish()
                return "refused"
        if (
            self.generation(v.grant) != v.generation
            or self.local.turn(v.grant) != v.state[2]
        ):
            raise Refused()
        v.lease = time.monotonic() + LEASE_SECONDS
        v.change("手机已接管，15 分钟无控制操作后自动交还。电脑键盘仍可用。")
        self.publish()
        return "taken"

    def write(self, v, op):
        if not self.owns(v):
            raise Refused()
        if op == "send" and (
            not v.draft or time.monotonic() >= v.expires or v.state[0] != "idle"
        ):
            raise Refused()
        if op == "interrupt" and (v.state[0] != "busy" or not v.state[2]):
            raise Refused()
        v.lease = time.monotonic() + LEASE_SECONDS
        text = v.draft
        turn = v.state[2]
        v.change("结果未知，请在电脑上核对。")

        def guard():
            if (
                not self.owns(v)
                or self.local.load(v.grant.sid) != v.grant
                or self.local.turn(v.grant) != turn
            ):
                raise Refused()

        try:
            agent = self.local.connect(v.grant)
            if op == "send":
                agent.send(text, guard=guard)
                v.note = "已向终端提交，等待 Claude Code 响应。"
            else:
                agent.interrupt(guard=guard)
                v.note = "已发出中断请求。"
        except LOCAL_ERRORS:
            v.note = "未能确认操作，请在电脑上核对输入框。不会自动重试。"
            return "unknown"
        finally:
            self.publish()
        return "submitted"

    def read(self, grant):
        snap = self.local.observe(grant)
        phase = snap.status if snap.status in STATES else "unknown"
        return phase, snap.waiting_for, self.local.turn(grant)

    def sync(self):
        v = self.view
        if not v:
            return False
        try:
            state = self.read(v.grant)
            generation = self.generation(v.grant)
        except (FileNotFoundError, Refused):
            self.detach()
            return False
        except LOCAL_ERRORS:
            state = ("unknown", None, None)
            generation = "locked"
        if state != v.state:
            v.change()
            v.state = state
        if generation != v.generation:
            v.generation = generation
            self.release(v, "电脑端更新了控制权限。")
        elif v.lease and not v.mobile:
            self.release(v, "接管已超时，已交还电脑。")
        task = v.interaction
        if task:
            if time.monotonic() >= task.expires:
                self.finish_interaction(
                    {}, "演示已超时" if task.demo else "已超时，请在电脑端处理"
                )
            elif state[2] != task.turn or (task.mid and not task.ready(state)):
                self.finish_interaction({}, "请求已失效")
        v.observe_progress()
        if v.draft and time.monotonic() >= v.expires:
            v.change("草稿已过期。")
        return True

    def publish(self):
        v = self.view
        task = v.interaction if v else None
        if task and (task.demo or self.owns(v)) and task.dirty and task.ready(v.state):
            body = task.render(v.grant.label)
            if task.mid:
                self.transport.patch(task.mid, body)
            else:
                task.mid = self.transport.create(v.chat, "interactive", body, task.uid)
            task.dirty = False
        if self.view and self.view.dirty:
            self.transport.patch(self.view.card_id, self.view.render())
            self.view.dirty = False
            self.view.progress_at = time.monotonic()

    def detach(self):
        self.finish_interaction({}, "连接已断开")
        old, self.view = self.view, None
        self.menu = None
        self.pending.clear()
        self.failures = self.retry_at = 0
        if old:
            try:
                self.transport.patch(
                    old.card_id, card("已断开", ["发送 /sessions 重新选择会话。"])
                )
            except Exception:  # noqa: BLE001 - revocation must not depend on the network
                LOG.warning("Could not close old card")

    def offer(self, event, respond):
        v = self.view
        if (
            v
            and v.available
            and event.get("policy", "open") == v.generation
            and v.accepts(event)
            and event.get("turn") == self.local.turn(v.grant)
        ):
            task = Interaction.new(event, v.grant, respond)
            if task:
                self.finish_interaction({}, "已有更新的请求")
                v.interaction = task
                v.dirty = True
                return
        try:
            respond({})
        except OSError:
            pass

    def finish_interaction(self, reply, message, *, patch=True):
        v = self.view
        if not v or not v.interaction:
            return False
        # Consume before any I/O. Even a timeout must never dispatch it again.
        task, v.interaction = v.interaction, None
        v.dirty = True
        try:
            if task.respond is not None:
                task.respond(reply)
            sent = True
        except OSError:
            message = "请求已结束，请在电脑端核对"
            sent = False
        if patch and task.mid:
            try:
                title = "交互演示" if task.demo else v.grant.label
                self.transport.patch(task.mid, card(title, [message]))
            except Exception:  # noqa: BLE001 - card cleanup must not replay a decision
                LOG.warning("Could not close interaction card")
        return sent

    def interact(self, r):
        v = self.view
        task = v.interaction if v else None
        if (
            not task
            or not task.mid
            or (r.chat, r.card, r.token) != (v.chat, task.mid, task.revision)
            or not self.sync()
            or v.interaction is not task
            or not task.ready(v.state)
            or (not task.demo and not self.owns(v))
        ):
            return "refused"
        reply = task.step(r.op, r.position)
        if reply is None:
            return "refused"
        if not task.demo:
            v.lease = time.monotonic() + LEASE_SECONDS
        if reply is False:
            self.publish()
            return
        if task.demo:
            if "picks" in reply:
                task.preview_demo_edit(reply)
                self.publish()
            else:
                outcome = {"allow": "模拟允许一次", "deny": "模拟拒绝"}.get(
                    reply.get("edit"), "已退出"
                )
                self.finish_interaction({}, f"{outcome}。演示结束，未修改任何文件。")
            return
        if not reply:
            self.finish_interaction({}, "已留给电脑处理")
            return
        if (
            not self.owns(v)
            or self.local.load(v.grant.sid) != v.grant
            or self.local.turn(v.grant) != task.turn
            or not task.ready(v.state)
        ):
            self.finish_interaction({}, "请求已失效")
            return "refused"
        sent = self.finish_interaction(reply, "已发送选择，最终结果以电脑端为准")
        return "submitted" if sent else "unknown"

    def notice(self, event):
        v = self.view
        if not v or not v.accepts(event):
            return
        name = event.get("event")
        if name not in ("UserPromptSubmit", "PreToolUse", "Stop", "StopFailure"):
            return
        if name == "PreToolUse" and not v.grant.replies:
            return
        turn = event.get("turn")
        # A hook can arrive before the next CLI observation or after a newer
        # turn has already started. Keep the CLI state authoritative for buttons.
        if turn and turn == self.local.turn(v.grant):
            now = time.monotonic()
            at = min(now, event.get("monotonic", now))
            if not v.progress or v.progress.turn != turn:
                v.progress = Progress(turn, at)
            previous = v.progress.line(v.state[0], now)
            v.progress.notice(event, at)
            if previous != v.progress.line(v.state[0], now):
                v.dirty = True
        if name != "Stop" or not v.grant.replies:
            return
        if turn:
            if turn in v.posted_turns:
                return
            v.posted_turns.append(turn)
        text = event.get("reply")
        if not isinstance(text, str) or not text.strip():
            v.change("本轮没有可同步的正文或回复过长，请在电脑端查看。")
            return
        self.enqueue(text)

    def enqueue(self, text, *, demo=False):
        guide = outline(text, force=demo)
        if guide:
            nonce = token()
            body = directory(self.view.grant.label, guide, nonce)
            self.queue([Pending(body, guide, uid=nonce)])
        else:
            self.queue([Pending(body) for body in posts(self.view.grant.label, text)])

    def open_section(self, r):
        v = self.view
        if not v or v.chat != r.chat or not v.grant.replies:
            return "refused"
        reading = v.readings.get(r.card)
        if (
            not reading
            or reading.nonce != r.token
            or time.monotonic() >= reading.expires
        ):
            return "refused"
        sections = reading.guide.sections
        if not 0 <= r.position <= len(sections) or not self.sync():
            return "refused"
        if r.position:
            body = sections[r.position - 1][1]
        else:
            body = reading.guide.full_text
        self.queue(
            [Pending(p) for p in posts(v.grant.label, body, mobile=bool(r.position))]
        )

    def queue(self, parts):
        v = self.view
        if len(parts) + len(self.pending) > self.pending.maxlen:
            v.change("待发送内容过多，请在电脑端查看。")
            return
        self.pending.extend(parts)

    def tick(self):
        if not self.sync():
            return
        now = time.monotonic()
        if self.view.review and self.view.review.expires <= now:
            self.view.review.changes.clear()
            self.view.review.progress.clear()
            self.view.review.dirty = False
        readings = self.view.readings
        for mid in list(readings):
            if readings[mid].expires <= now:
                del readings[mid]
        if now < self.retry_at:
            return
        try:
            self.publish()
            if self.pending and self.view.state[0] != "unknown":
                item = self.pending[0]
                if now < item.expires:
                    self.local.connect(self.view.grant)
                    kind = "interactive" if item.guide else "post"
                    mid = self.transport.create(
                        self.view.chat, kind, item.body, item.uid
                    )
                    if item.guide:
                        if len(readings) >= 8:
                            del readings[next(iter(readings))]
                        readings[mid] = Reading(item.uid, item.guide)
                else:
                    self.view.change("部分回复发送超时，请在电脑端查看。")
                self.pending.popleft()
            review = self.view.review
            if review and review.dirty and self.view.state[0] != "unknown":
                self.update_review(self.view, review)
        except Exception:
            self.failures = min(self.failures + 1, 5)
            self.retry_at = time.monotonic() + 2**self.failures
            raise
        self.failures = 0
