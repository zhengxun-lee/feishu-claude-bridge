"""Bounded read-only Git snapshots for a directory explicitly shared at launch."""

import hashlib
import os
import re
import selectors
import signal
import subprocess
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path

from .feishu import button, card, posts

PAGE = 8
MAX_OUTPUT = 2 * 1024 * 1024


class ReviewError(ValueError):
    pass


def _git(root, *args):
    # Never inherit a different index/worktree, invoke a shell, page output,
    # update the index opportunistically or wait for a credential prompt.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "FEISHU_"))}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    command = [
        "git",
        "--no-pager",
        "--literal-pathspecs",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.quotePath=false",
        *args,
    ]
    end = time.monotonic() + 3
    data = bytearray()
    with (
        subprocess.Popen(
            command,
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as proc,
        selectors.DefaultSelector() as poll,
    ):
        try:
            poll.register(proc.stdout, selectors.EVENT_READ)
            while True:
                left = end - time.monotonic()
                if left <= 0 or not poll.select(left):
                    raise ReviewError("Git 读取超时，请在电脑端查看。")
                part = os.read(proc.stdout.fileno(), 65536)
                if not part:
                    break
                data.extend(part)
                if len(data) > MAX_OUTPUT:
                    raise ReviewError("变更超过手机预览上限，请在电脑端查看。")
            if proc.wait(timeout=max(0, end - time.monotonic())):
                raise ReviewError("无法读取 Git 工作区，请检查共享目录。")
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    return bytes(data)


def identity(root):
    root = Path(root)
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ReviewError("共享路径已改变。")
    git_dir = Path(
        os.fsdecode(_git(root, "rev-parse", "--absolute-git-dir").rstrip(b"\n"))
    )
    if (
        not git_dir.is_absolute()
        or _git(root, "rev-parse", "--is-inside-work-tree") != b"true\n"
    ):
        raise ReviewError("请在 Git 工作区内启用 --diff。")
    return "/".join(f"{st.st_dev}-{st.st_ino}" for st in (root.stat(), git_dir.stat()))


@dataclass(frozen=True)
class Change:
    path: str
    staged: bool
    added: int
    removed: int
    patch: str = field(repr=False, compare=False)
    unavailable: str = ""
    fingerprint: bytes = field(default=b"", repr=False)

    @property
    def layer(self):
        return "暂存" if self.staged else "工作区"

    @property
    def count(self):
        return self.unavailable or f"+{self.added} −{self.removed}"

    @property
    def summary(self):
        return f"{self.layer} · {self.count} · {self.path}"

    @property
    def short_name(self):
        name = Path(self.path).name
        width = 0
        for i, ch in enumerate(reversed(name)):
            width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
            if width > 17:
                return "…" + name[-i:]
        return name


def _changes(root, staged, path="."):
    args = [
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--ignore-submodules=all",
        "--no-renames",
        "--relative",
        "--no-indent-heuristic",
        "--numstat",
        "-z",
        "--patch",
        "--unified=3",
        "--src-prefix=a/",
        "--dst-prefix=b/",
    ]
    if staged:
        args.append("--cached")
    raw = _git(root, *args, "--", path)
    if not raw:
        return []
    stats, sep, content = raw.partition(b"\0\0")
    patches = re.split(rb"(?m)^diff --git ", content)
    rows = stats.split(b"\0")
    if not sep or patches[0] or len(patches) != len(rows) + 1:
        raise ReviewError("Git 输出无法安全分段，请在电脑端查看。")
    changes = []
    for row, patch in zip(rows, patches[1:]):
        added, removed, name = row.split(b"\t", 2)
        name = name.decode()
        if (
            not name.isprintable()
            or len(name) > 240
            or name.startswith("/")
            or ".." in Path(name).parts
        ):
            raise ReviewError("有文件名不适合手机展示，请在电脑端查看。")
        reason = ""
        text = ""
        if added == b"-":
            reason = "二进制"
            added = removed = 0
        elif len(patch) > 128 * 1024 or any(
            len(line) > 6500 for line in patch.splitlines()
        ):
            reason = "过长"
        else:
            try:
                text = "diff --git " + patch.decode()
            except UnicodeDecodeError:
                reason = "非 UTF-8"
        # A list needs metadata only. Keep the full text only for the single
        # file explicitly requested, and recheck even same-line-count changes.
        changes.append(
            Change(
                name,
                staged,
                int(added),
                int(removed),
                text if path != "." else "",
                reason,
                hashlib.sha256(patch).digest(),
            )
        )
    return changes


def validate(grant):
    if not grant.diff_root or identity(grant.diff_root) != grant.diff_id:
        raise ReviewError("共享目录已失效，请在电脑端重新共享。")


def snapshot(grant):
    validate(grant)
    root = grant.diff_root
    if _git(root, "ls-files", "-u", "-z", "--", "."):
        raise ReviewError("存在合并冲突，请先在电脑端处理。")
    changes = _changes(root, True) + _changes(root, False)
    others = _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", ".")
    if len(changes) > 500:
        raise ReviewError("超过 500 项变更，请在电脑端查看。")
    changes.sort(key=lambda c: c.path)
    return Review(changes, others.count(b"\0"))


@dataclass
class Review:
    changes: list[Change]
    untracked: int
    demo: bool = False
    mid: str = ""
    revision: str = field(default_factory=lambda: uuid.uuid4().hex)
    expires: float = field(default_factory=lambda: time.monotonic() + 600)
    captured: str = field(default_factory=lambda: time.strftime("%H:%M:%S"))
    page: int = 0
    # Keyed by path, Git layer and fingerprint, so a refresh can preserve
    # progress for unchanged patches even if their positions move.
    progress: dict[Change, tuple[int, int]] = field(default_factory=dict)
    selected: int = -1
    part: int = 0
    parts: int = 0
    dirty: bool = False

    @property
    def pages(self):
        # Keep both layers of one file on the same page.
        starts = [0]
        for i in range(1, len(self.changes)):
            if i - starts[-1] == PAGE:
                shared = self.changes[i - 1].path == self.changes[i].path
                starts.append(i - 1 if shared else i)
        return [range(a, b) for a, b in zip(starts, starts[1:] + [len(self.changes)])]

    def inherit(self, previous):
        self.progress = {
            c: previous.progress[c] for c in self.changes if c in previous.progress
        }
        self.page = min(previous.page, len(self.pages) - 1)

    def marker(self, change):
        if change not in self.progress:
            return ""
        sent, total = self.progress[change]
        return "✓ " if sent == total else f"({sent}/{total}) "

    def next_item(self):
        visible = self.pages[self.page]
        if self.selected not in visible or self.part < self.parts:
            return None
        for offset in range(1, len(visible)):
            index = visible.start + (self.selected - visible.start + offset) % len(
                visible
            )
            change = self.changes[index]
            sent, total = self.progress.get(change, (0, 1))
            if not change.unavailable and sent < total:
                return index
        return None

    def record(self, index, part, total):
        self.selected, self.part, self.parts = index, part + 1, total
        change = self.changes[index]
        before, _ = self.progress.get(change, (0, total))
        self.progress = {**self.progress, change: (max(before, self.part), total)}

    def render(self, label):
        pages = self.pages
        visible = pages[self.page]
        files = len({c.path for c in self.changes})
        title = "Git 变更演示" if self.demo else f"{label} · Git 变更"
        previewable = sum(not c.unavailable for c in self.changes)
        opened = sum(a == b for a, b in self.progress.values())
        lines = [
            f"{files} 个文件 · {len(self.changes)} 项变更 · +{sum(c.added for c in self.changes)} −{sum(c.removed for c in self.changes)}"
        ]
        if visible:
            rows = []
            for path, group in groupby(visible, key=lambda i: self.changes[i].path):
                layers = []
                for i in group:
                    c = self.changes[i]
                    layers.append(f"{self.marker(c)}{i + 1}. {c.layer} {c.count}")
                rows.append(path + "\n" + "   ".join(layers))
            lines.append("\n\n".join(rows))
        else:
            lines.append("已跟踪文件没有改动。")
        buttons = []
        if self.page:
            buttons.append(button("上一页", "diff_prev", self.revision))
        if self.page + 1 < len(pages):
            buttons.append(button("下一页", "diff_next", self.revision))
        buttons.append(button("刷新变更", "diff_refresh", self.revision))
        body = card(title, lines)
        if visible:
            choices = []
            for slot, i in enumerate(visible, 1):
                c = self.changes[i]
                choices.append(
                    {
                        "value": str(slot),
                        "text": {
                            "tag": "plain_text",
                            "content": f"{self.marker(c)}{i + 1}. {c.summary[:54]}",
                        },
                    }
                )
            picker = {
                "tag": "select_static",
                "placeholder": {"tag": "plain_text", "content": "选文件查看差异"},
                "value": {"op": "diff_file", "token": self.revision},
                "options": choices,
            }
            body["elements"].append({"tag": "action", "actions": [picker]})
        if self.part < self.parts:
            text = f"继续第 {self.selected + 1} 项 · {self.part + 1}/{self.parts}"
            buttons.insert(0, button(text, "diff_more", self.revision))
        elif (nxt := self.next_item()) is not None:
            c = self.changes[nxt]
            buttons.insert(
                0,
                button(
                    f"打开第 {nxt + 1} 项 · {c.short_name}", "diff_open", self.revision
                ),
            )
        if len(buttons) > 2:
            body["elements"].append({"tag": "action", "actions": [buttons.pop(0)]})
        body["elements"].append({"tag": "action", "actions": buttons})
        notes = ["示例数据" if self.demo else self.captured]
        if previewable:
            notes.append(f"已展开 {opened}/{previewable} 项")
        if len(pages) > 1:
            notes.append(f"{self.page + 1}/{len(pages)} 页")
        if self.untracked:
            notes.append(f"未跟踪 {self.untracked} 个")
        body["elements"].append(
            {
                "tag": "note",
                "elements": [{"tag": "plain_text", "content": " · ".join(notes)}],
            }
        )
        return body

    def detail(self, grant, index):
        change = self.changes[index]
        if change.unavailable:
            raise ReviewError(f"该项为{change.unavailable}内容，请在电脑端查看。")
        if not self.demo:
            validate(grant)
            current = _changes(grant.diff_root, change.staged, change.path)
            if current != [change]:
                raise ReviewError("该文件已变动，请点「刷新变更」重新选择。")
            change = current[0]
        # Do not let Markdown examples inside a patch terminate the outer fence.
        longest = max((len(m) for m in re.findall(r"`+", change.patch)), default=0)
        if longest > 60:
            raise ReviewError("片段无法安全排版，请在电脑端查看。")
        fence = "`" * max(longest + 1, 3)
        return list(
            posts(
                f"{index + 1}. {change.short_name} · {change.layer}",
                f"{fence}diff\n{change.patch}{fence}",
                6500,
                mobile=False,
            )
        )


def example():
    return Review(
        [
            Change(
                "app/theme.py",
                True,
                1,
                1,
                "@@ -1 +1 @@\n-THEME = 'light'\n+THEME = 'dark'\n",
            ),
            Change(
                "app/theme.py",
                False,
                1,
                1,
                "@@ -1 +1 @@\n-THEME = 'dark'\n+THEME = 'system'\n",
            ),
            Change(
                "tests/test_theme.py",
                False,
                2,
                0,
                "@@ -2,0 +3,2 @@\n+def test_theme():\n+    assert THEME == 'system'\n",
            ),
            Change(
                "README.md",
                False,
                1,
                1,
                "@@ -4 +4 @@\n-默认使用浅色主题。\n+默认主题跟随系统。\n",
            ),
        ],
        1,
        demo=True,
    )
