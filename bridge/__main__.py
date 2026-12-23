"""Feishu Claude Bridge · 通过飞书私聊查看和接管本机共享的 Claude Code 会话。"""

import argparse
import os
import sys
import uuid
from pathlib import Path

import yaml

from .control import registry
from .handoff import set_locked
from .local import Local, launch


def settings(env, path, require_secret):
    try:
        data = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
    except yaml.YAMLError:
        raise ValueError("config.yaml 格式错误") from None
    if not isinstance(data, dict) or not all(
        isinstance(data.get(section, {}), dict) for section in ("feishu", "security")
    ):
        raise ValueError("config.yaml 中 feishu 和 security 需要使用映射结构")
    feishu = data.get("feishu", {})
    app = env.get("FEISHU_APP_ID") or feishu.get("app_id", "")
    secret = env.get("FEISHU_APP_SECRET") or feishu.get("app_secret", "")
    owners = data.get("security", {}).get("allowed_user_ids", [])
    if env.get("FEISHU_OWNER_OPEN_ID"):
        owners = [env["FEISHU_OWNER_OPEN_ID"]]
    if not isinstance(app, str) or not app.startswith("cli_") or len(app) <= 4:
        raise ValueError("请配置 FEISHU_APP_ID")
    if require_secret and (
        not isinstance(secret, str)
        or not secret.strip()
        or secret == "FEISHU_APP_SECRET"
    ):
        raise ValueError("请配置 FEISHU_APP_SECRET")
    if not (
        isinstance(owners, list)
        and len(owners) == 1
        and isinstance(owners[0], str)
        and owners[0].startswith("ou_")
        and len(owners[0]) > 3
    ):
        raise ValueError("请在配置文件或 FEISHU_OWNER_OPEN_ID 中指定唯一的个人 open_id")
    return app, secret, owners[0]


def main():
    parser = argparse.ArgumentParser(prog="feishu", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pair", help="通过一次性私聊码绑定个人 open_id")
    commands.add_parser("serve", help="启动独立飞书长连接")
    start = commands.add_parser("start", help="启动并共享一个新的 Claude Code 会话")
    start.add_argument("--name", default="本地会话")
    start.add_argument(
        "--diff", action="store_true", help="按需共享当前目录下已跟踪文件的 Git 变更"
    )
    start.add_argument("--replies", action="store_true", help="将新回复正文同步到飞书")
    start.add_argument(
        "--control", action="store_true", help="允许确认后提交短消息或中断"
    )
    start.add_argument(
        "--questions", action="store_true", help="允许在手机查看并回答选择题"
    )
    start.add_argument(
        "--review-edits",
        action="store_true",
        help="允许在手机查看路径与替换片段、逐次审批 Edit",
    )
    commands.add_parser(
        "reclaim", help="收回控制并禁止手机再次接管，保留订阅"
    ).add_argument("id")
    commands.add_parser("allow-mobile", help="重新允许该会话申请手机接管").add_argument(
        "id"
    )
    commands.add_parser("revoke", help="撤销共享，不结束 Claude Code").add_argument(
        "id"
    )
    args = parser.parse_args()
    if (
        args.command == "start"
        and (args.questions or args.review_edits)
        and not (args.control and args.replies)
    ):
        parser.error("远程答题和编辑审批需要同时开启 --control 与 --replies")
    config_path = Path(__file__).resolve().parents[1] / "config.yaml"
    if args.command == "pair":
        from .pair import pair

        pair(config_path)
        return
    if args.command in ("reclaim", "allow-mobile"):
        sid = str(uuid.UUID(args.id))
        locked = args.command == "reclaim"
        set_locked(registry(os.environ) / sid, locked)
        print("已收回控制，手机仅可查看" if locked else "已允许手机重新申请接管", sid)
        return
    if args.command == "revoke":
        sid = str(uuid.UUID(args.id))
        (registry(os.environ) / sid / "share.json").unlink(missing_ok=True)
        print("共享已撤销", sid)
        return
    app, secret, owner = settings(
        os.environ,
        config_path,
        args.command == "serve",
    )
    if args.command == "start":
        launch(
            args.name,
            app,
            owner,
            args.replies,
            args.control,
            questions=args.questions,
            review_edits=args.review_edits,
            diff=args.diff,
        )
    else:
        from .runtime import serve

        serve(Local(os.environ, app, owner), secret)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        pass
