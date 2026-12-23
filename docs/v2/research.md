# 同会话控制的技术选型

2026-12-23 阅读以下固定版本的源码。只做静态比较，没有运行第三方项目，也没有据此做性能排名。

## 四个实现的取舍

| 参照 | 实现和依据 | 对本项目的影响 |
|---|---|---|
| Happy · c49a953 | Claude CLI 的 [loop.ts](https://github.com/slopus/happy/blob/c49a9534d697b318fdfa91e5b3e5a1eee282935e/packages/happy-cli/src/claude/loop.ts#L78-L110) 在 local 和 remote launcher 间切换。[BasePermissionHandler](https://github.com/slopus/happy/blob/c49a9534d697b318fdfa91e5b3e5a1eee282935e/packages/happy-cli/src/utils/BasePermissionHandler.ts#L79-L95) 按请求 ID 找到待处理项并在交付结果前移除。 | 显式区分控制端和会话生命周期。先消费再处理审批，避免等待线程清理前重复提交决定。对本项目额外要求交互进程 PID 不变。 |
| cc-connect · 1d319c8 | [session.go](https://github.com/chenhg5/cc-connect/blob/1d319c82e8cbeb405671de516dd16ae305017f20/agent/claudecode/session.go#L320-L348) 使用双向 stream-json 和 stdio 审批。[进度卡片](https://github.com/chenhg5/cc-connect/blob/1d319c82e8cbeb405671de516dd16ae305017f20/platform/feishu/progress_card_entity.go#L375-L408) 对元素求差，更新成功才推进显示状态，短暂错误保留原卡片。 | 对应用自己创建的无头任务很合适。不能由此推断能控制任意已打开的 TUI。飞书侧借鉴增量更新和失败后保留已确认版本。 |
| claude-code-feishu · 755bdc3 | [bridge.mjs](https://github.com/ruodou233/claude-code-feishu/blob/755bdc39d4ffb272220298ec82d0b61fb7bfb4dc/bridge.mjs#L280-L308) 关联话题与会话，在 Stop 后从对话记录取本轮输出，使用已发 UUID 去重。[输入路径](https://github.com/ruodou233/claude-code-feishu/blob/755bdc39d4ffb272220298ec82d0b61fb7bfb4dc/bridge.mjs#L326-L375) 依赖 CLI 内部通信机制。 | 借鉴话题路由和回复去重。避开未公开的通信协议和内部令牌。实测中断缺少 Stop，需补查会话状态。 |
| AgentCLI Bridge · ba21d7e | [live.py](https://github.com/zeal-up/AgentCLI_Bridge/blob/ba21d7e9816d8f2944959a415d77fda2159e6d64/bridge/agents/live.py#L54-L116) 提供 cwd 到 PID 的映射和进程树到窗格的查找。[输入路径](https://github.com/zeal-up/AgentCLI_Bridge/blob/ba21d7e9816d8f2944959a415d77fda2159e6d64/bridge/agents/live.py#L132-L199) 处理字面文本、换行和提交后的画面验证。 | cwd 在同仓库多会话时不唯一。本项目采用主动登记和专用窗格，输入回显有歧义时不发送 Enter。 |

## 当前选择

- **发现和观测** 使用 [Claude Code Agent View](https://code.claude.com/docs/en/agent-view) 的 `claude agents --json` 与本机受管清单求交。以 UUID 和 PID 精确匹配 interactive 实例。状态可查询不意味着存在同等的输入 API。
- **事件** 使用 [Claude Code Hooks](https://code.claude.com/docs/en/hooks) 采集 UserPromptSubmit、PreToolUse、Stop。已在回放中通过启动参数加载临时 Hook，真实手动模式没有改动用户的 Hook 配置。启用手机问答或编辑审批后，另通过 PermissionRequest 处理符合条件的请求。
- **控制** 选择独立 tmux 服务托管原生 Claude Code。它负责持有 PTY 和屏幕，控制器可以反复退出再连。直接管理 PTY 也可行，但需要额外实现终端附着、屏幕复原与窗口尺寸处理，尚未做实测对比。独立终端程序无需先开发飞书 UI 就能复现状态切换。
- **当前限制** [Channels](https://code.claude.com/docs/en/channels) 对认证方式有要求。保留第三方模型场景，暂不将它作为接入前提。真实 DeepSeek 和原有任意终端均尚未验证。若需手机端创建独立任务，可另行比较历史 resume 与 stream-json 后端，不能在会话丢失时静默切换。
- **下一种后端** 已用本机 Codex CLI 0.180.0-alpha.5 导出 App Server schema。可通过 `codex app-server generate-json-schema --out /tmp/bridge-schema` 复查。该版本的 `v2/TurnSteerParams.json` 必填 threadId、expectedTurnId、input，`v2/TurnInterruptParams.json` 需要 threadId、turnId。可在协议层拒绝旧轮次输入。尚未实现 Codex 适配，不预设能直接接管其他进程中的线程。

## 飞书展示

最终回复使用[飞书消息的 post / md](https://open.feishu.cn/document/server-docs/im-v1/message-content-description/create_json?lang=zh-CN)，执行状态和操作按钮使用交互卡片。终端截图和日志不会自动发往聊天。查看[手机阅读效果](../../README.md#手机上能做什么)或[分段规则](feishu.md#在手机上读长回复)。
