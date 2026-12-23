"""One-time owner pairing, with no remote command handler or outbound messages."""

import json
import os
import re
import secrets
import signal
import tempfile
import time
from pathlib import Path

import yaml


def sender(data, app, code):
    header, event = data.header, data.event
    if not header or header.app_id != app or not event:
        return None
    user, message = event.sender, event.message
    if (
        not user
        or user.sender_type != "user"
        or not user.sender_id
        or not message
        or message.chat_type != "p2p"
        or message.message_type != "text"
    ):
        return None
    try:
        text = json.loads(message.content).get("text")
    except (TypeError, ValueError, AttributeError):
        return None
    owner = user.sender_id.open_id
    if (
        isinstance(text, str)
        and text.strip() == code
        and isinstance(owner, str)
        and re.fullmatch(r"ou_[A-Za-z0-9_-]+", owner)
    ):
        return owner
    return None


def updated(source, app, owner):
    """Keep credentials, comments and all other settings byte-for-byte."""
    data = yaml.safe_load(source)
    security = data.get("security", {})
    if data["feishu"]["app_id"] != app or security.get("allowed_user_ids") not in (
        [],
        [""],
    ):
        raise ValueError("应用不一致或已有用户，请在本地检查 config.yaml")
    pattern = r'(?m)^( +allowed_user_ids:)[ \t]*(?:\[\]|\n +-[ \t]*"")'
    result, count = re.subn(pattern, lambda m: m[1] + ' ["' + owner + '"]', source)
    security["allowed_user_ids"] = [owner]
    if count != 1 or yaml.safe_load(result) != data:
        raise ValueError("请使用示例配置中空的 allowed_user_ids 列表")
    return result


def save(path, original, app, owner):
    new = updated(original, app, owner)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        tmp = Path(output.name)
        output.write(new.encode())
    try:
        if path.is_symlink() or path.read_text() != original:
            raise ValueError("配置已变化，配对取消")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def pair(path):
    import lark_oapi as lark

    if not path.is_file() or path.is_symlink():
        raise ValueError("配对需要本地 config.yaml")
    source = path.read_text()
    try:
        config = yaml.safe_load(source)["feishu"]
        app = config["app_id"]
        secret = config["app_secret"]
        updated(source, app, "ou_validation")
    except (yaml.YAMLError, TypeError, KeyError, AttributeError):
        raise ValueError("config.yaml 格式错误") from None
    if not app or not secret or secret == "FEISHU_APP_SECRET":
        raise ValueError("请先填写本地应用凭证")
    if os.getenv("FEISHU_OWNER_OPEN_ID") or os.getenv("FEISHU_APP_ID", app) != app:
        raise ValueError("请先取消与本地配对冲突的环境变量")
    code = "pair-" + secrets.token_hex(8)
    deadline = time.monotonic() + 600
    bound = False

    def on_message(data):
        nonlocal bound
        who = sender(data, app, code)
        if bound or not who or time.monotonic() >= deadline:
            return
        bound = True
        try:
            save(path, source, app, who)
            print("配对成功，已将个人 open_id 保存到本地。", flush=True)
        except (OSError, ValueError):
            print("无法更新本地配置，请检查文件后重新配对。", flush=True)
        signal.alarm(1)

    def finish(*_):
        if not bound:
            print("本次配对超时。", flush=True)
        raise SystemExit(0 if bound else 1)

    dispatcher = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )
    client = lark.ws.Client(
        app, secret, event_handler=dispatcher, log_level=lark.LogLevel.CRITICAL
    )
    signal.signal(signal.SIGALRM, finish)
    signal.alarm(600)
    print("仅限机器人私聊，10 分钟内发送", code, flush=True)
    try:
        client.start()
    except Exception as error:  # noqa: BLE001 - SDK errors may contain credentials
        raise RuntimeError(f"连接失败 ({type(error).__name__})") from None
