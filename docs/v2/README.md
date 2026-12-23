# 本地会话接管与回放

用两个本地进程模拟电脑和手机，验证切换控制端后 Claude Code 能否保留进程和上下文。需要用飞书实际接管时，请看[飞书接入手册](feishu.md)。

- [技术选型与源码对比](research.md)
- [架构与故障处理](design.md)
- [本地控制器](../../bridge_v2/control.py) · [回放程序](../../experiments/replay.py) · [会话测试](../../tests/test_session.py)

## 在本机复现

实测环境为 Linux、Python 3.12.3、tmux 3.4、Claude Code 2.1.310 原生可执行文件、lark-oapi 1.10.0。需要 Git，中文环境需支持 UTF-8。所有命令从仓库根目录运行。

```bash
uv venv --python 3.12
uv pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q -s -rxX
.venv/bin/python -m experiments.replay
```

已有可用虚拟环境时直接执行最后两行。pytest 独立于 tmux 和 Claude Code。回放使用标准库，需要已安装的真实 Claude Code 和 tmux。它启动临时 HOME、空 Git 仓库、独立 tmux 服务和监听 127.0.0.1 随机端口的模拟 Messages API，使用占位凭证，只提供 AskUserQuestion 工具。只有临时项目路径和信任提示符合预期时才会选择信任。退出时关闭临时 tmux 服务并清理临时目录。无需配置飞书、DeepSeek 或真实模型密钥。

### 通过标准

1. 给新交互实例分配 UUID，记录窗格和 PID。模拟电脑端输入，等屏幕出现 `LOCAL_OK`。
2. 另起控制器进程，分别执行 list、show、send。模拟服务只有在新请求含中文消息及上一轮回复时才发回 `REMOTE_OK`。
3. 模拟服务触发实际的 AskUserQuestion。CLI 报告 `waiting / input needed`，控制器确认固定的 Alpha 选项。服务端收到工具结果才返回 `CHOICE_OK`。再次提交旧快照会被拒绝。
4. 服务端阻塞下一次请求。控制端在 busy 状态发 Esc。实测 CLI 可能恢复原输入为草稿，控制端必须拒绝续写。此处只有模拟电脑键盘会清空已识别的测试草稿。
5. 电脑端再次输入，模型请求仍包含控制端的上一轮结果，收到 `LOCAL_AGAIN`。核对 Hooks 中的会话 ID，并检查关闭终端后输入被拒绝。

### 实测结果

在同一台机器依次启动三次新会话，三次完整通过。独立进程提交中文续问到控制器观察到模拟回复的用时依次为 **1.090、1.180、1.029 秒**。计时包含控制器与 CLI 启动、回显检查、模型模拟与状态轮询。三次仅用于复现，不推算 P95，也不能代表飞书网络或真实模型延迟。

三次都观测到 5 次 UserPromptSubmit、1 次 PreToolUse、4 次 Stop。被中断的请求没有对应的 Stop。因此恢复逻辑需要主动查询状态，不能只等 Stop。

## 两个终端手动体验

下面会使用本机真实 Claude Code 配置和模型额度。本地控制器只能操作由它创建的专用会话。电脑端在目标项目目录中执行以下命令，按正常流程完成初次信任与登录。

```bash
export PYTHONPATH="$HOME/feishu-claude-bridge"
python3 -m bridge_v2.control start
```

第二个终端在仓库根目录执行以下命令。把列表第一列的完整 UUID 填入变量。

```bash
python3 -m bridge_v2.control list
sid='填入完整 UUID'
python3 -m bridge_v2.control show "$sid"
python3 -m bridge_v2.control send "$sid" '概括上一个回答'
python3 -m bridge_v2.control interrupt "$sid"  # 仅在 busy 时使用
```

电脑端用 tmux 的 Ctrl+B、D 分离，重新连接可运行 `python3 -m bridge_v2.control attach "$sid"`。在原 Claude Code 里用 `/exit` 结束。控制器只在 `~/.cache/feishu-bridge-lab/<UUID>/` 保存绑定信息与空锁文件，结束后这些小文件仍会保留。Claude Code 自身的会话留存策略不变。

**请不要把本地控制器直接暴露给网络。** 它仅支持本机 Linux 单用户环境，短消息限 45 个可打印字符且不允许换行。show 会显示终端可见区域，可能包含敏感内容。本地控制器仅操作受管终端。要在手机上审核编辑或回答问题，请按[飞书交互指南](feishu.md#手机回答问题和审核编辑)开启对应权限。界面识别依赖本次 CLI 的提示符布局。若回显不匹配，程序不会自动按 Enter 或重试，应在电脑端查看草稿。两个控制进程使用文件锁，但电脑键盘与控制器之间仍存在竞态。
