"""Per-binding, per-turn progress. Never use telemetry to authorize a write."""

from dataclasses import dataclass

ACTIVE = ("busy", "waiting")
TOOLS = {
    "Read": "读取文件",
    "Grep": "搜索内容",
    "Glob": "查找文件",
    "Edit": "编辑文件",
    "Write": "写入文件",
    "Bash": "运行命令",
    "AskUserQuestion": "提问",
    "WebSearch": "网络搜索",
    "WebFetch": "读取网页",
    "Agent": "调用子代理",
}


def duration(seconds):
    if seconds < 1:
        return "不到 1 秒"
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes} 分 {seconds} 秒" if minutes else f"{seconds} 秒"


@dataclass
class Progress:
    turn: str
    start: float
    exact_start: bool = False
    end: float | None = None
    failed: bool = False
    last_tool: str = ""
    last_tool_at: float = 0

    def notice(self, event, at):
        if self.end is not None:
            return
        name = event["event"]
        if name == "UserPromptSubmit":
            if not self.exact_start:
                self.start = at
                self.exact_start = True
        elif name == "PreToolUse" and at >= self.last_tool_at:
            self.last_tool = TOOLS.get(event.get("tool"), "其他工具")
            self.last_tool_at = at
        elif name in ("Stop", "StopFailure"):
            self.end = at
            self.failed = name == "StopFailure"

    def line(self, phase, now):
        if phase == "unknown":
            return ""
        if self.end is not None:
            status = "本轮失败，请查看电脑端" if self.failed else "本轮结束"
            if self.exact_start:
                status += " · 用时 " + duration(self.end - self.start)
            return status
        if phase not in ACTIVE:
            return ""
        caption = "本轮已用 " if self.exact_start else "已观察 "
        line = caption + duration(now - self.start)
        if self.last_tool:
            line += f"\n最近请求 · {self.last_tool}"
        return line
