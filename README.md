<p align="center">
  <img src="docs/assets/logo.png" width="118" alt="Feishu Claude Bridge 蓝橙桥拱与终端提示符">
</p>

<h1 align="center">Feishu Claude Bridge</h1>

<p align="center">
  <strong>用飞书接管电脑上的 Claude Code 会话</strong>
</p>
<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#手机上能做什么">手机演示</a> ·
  <a href="#一次确认如何到达原终端">工作原理</a> ·
  <a href="docs/v2/feishu.md">完整手册</a>
</p>

<table align="center">
  <tr>
    <th width="59%">Claude Code 终端回放</th>
    <th width="41%">飞书真机截图</th>
  </tr>
  <tr>
    <td align="center" valign="middle">
      <a href="docs/assets/terminal.gif">
        <picture>
          <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/terminal.png">
          <img src="docs/assets/terminal.gif" width="540" alt="真实 Claude Code 终端回放。读取主题配置，接收续问，等待编辑审批，通过 Hook 后修改文件，最后在原终端确认结果。">
        </picture>
      </a>
    </td>
    <td align="center" valign="middle">
      <a href="docs/assets/phone-handover.png"><img src="docs/assets/phone-handover.png" width="368" alt="飞书手机端显示已交还电脑，继续同步此会话，可再次点手机接管。"></a>
    </td>
  </tr>
</table>

在电脑上查到默认主题是 `dark`。离开工位后，在飞书里接着说「把默认主题改为跟随系统」。核对差异，点「允许一次」并确认。交还电脑后，回到原终端继续检查改动。

<p align="center"><sub>左图回放真实终端输出，Claude Code 在临时 Git 仓库中完成编辑。模型响应和飞书收发由本地模拟。右图来自另一次手机联调。<a href="docs/assets/terminal.png">查看编辑结果原图</a></sub></p>

Claude Code 在你的电脑上运行，tmux 保持会话，飞书负责收发消息。桥接进程主动连接飞书，无需开放公网入站端口或自建中转服务器。保持电脑在线，就能用自己的飞书账号在多个共享会话之间切换。

> [!IMPORTANT]
> 手机只能连接通过 `feishu start` 新建并共享的会话，每次跟踪一个。示例中的手机编辑审批需开启 [`--replies --control --review-edits`](#按需开放权限)。普通终端里已经运行的 Claude Code 不会出现在列表中。每个飞书应用只需运行一个接收端。

## 手机上能做什么

下面三张图均截自飞书手机客户端，展示机器人发送的示例内容。点击图片可以查看原图。

<table align="center">
  <tr>
    <th width="33%">Git 差异</th>
    <th width="34%">Python 代码</th>
    <th width="33%">矩阵与公式</th>
  </tr>
  <tr>
    <td align="center" valign="middle"><a href="docs/assets/phone-changes.png"><img src="docs/assets/phone-changes.png" width="300" alt="同一文件的工作区和暂存区差异分开显示，删除行为红色，新增行为绿色。"></a></td>
    <td align="center" valign="middle"><a href="docs/assets/phone-code.png"><img src="docs/assets/phone-code.png" width="300" alt="飞书原生 Python 代码块，保留缩进、中文注释和语法高亮，右上角有复制按钮。"></a></td>
    <td align="center" valign="middle"><a href="docs/assets/phone-matrix.png"><img src="docs/assets/phone-matrix.png" width="300" alt="注意力权重矩阵和两行对齐的加权和公式。"></a></td>
  </tr>
</table>

- **审查代码**　发送 `/变更演示` 试读示例。要看项目中的改动，启动时开启 `--diff`，再发送 `/diff`。同一文件在暂存区和工作区的改动可以分别展开。
- **阅读长回复**　开启 `--replies` 后发送 `/demo`，从[章节目录](docs/assets/mobile-math.png)跳到指定内容。手机上也能[把宽表格按行展开](docs/assets/mobile-reader.jpg)。
- **交还控制**　点「交还电脑」保留订阅，点「断开」停止订阅，两者都会保留本地会话。

## 快速开始

准备 Linux、Python 3.12、[uv](https://docs.astral.sh/uv/)、Git、tmux 和能在本机正常运行的原生 Claude Code。只想验证接管流程，可以直接跳到[离线验证](#离线验证)，无需飞书凭证。

### 1. 安装并配置机器人

进入项目根目录。如果已经创建了虚拟环境，跳过第一行。

```bash
uv venv --python 3.12
uv pip install -r requirements.txt
./scripts/feishu --help
(umask 077 && cp -n config.example.yaml config.yaml)
```

在飞书自建应用中启用机器人，配置私聊收发消息和更新卡片的权限。选择长连接，订阅 `im.message.receive_v1` 和 `card.action.trigger`，并发布到自己的可用范围。需要先建立连接才能保存订阅时，运行下一步的配对命令后再回到后台保存。详见[飞书配置和事件订阅](docs/v2/feishu.md#配置飞书应用机器人)。

在本地 `config.yaml` 中填写 `feishu.app_id` 和 `feishu.app_secret`。首次配对保留 `security.allowed_user_ids: []`。请勿提交凭证。

### 2. 在终端 A 配对并启动服务

```bash
./scripts/feishu pair
```

在 10 分钟内用自己的飞书账号私聊机器人，发送终端显示的一次性配对码。终端提示成功后，检查配置中只有自己的 Open ID。已配置本人 Open ID 时跳过配对。

```bash
./scripts/feishu serve
```

保持服务运行。也可以使用[环境变量配置](docs/v2/feishu.md#配置飞书应用机器人)。

### 3. 在终端 B 共享一个会话

从桥接项目根目录打开第二个终端。先用临时目录体验操作，下面只开启回复同步和短指令控制。

```bash
bridge="$PWD/scripts/feishu"
demo_dir="$(mktemp -d)"
cd "$demo_dir" && "$bridge" start --name 手机试用 --replies --control
```

在电脑上完成 Claude Code 的启动提示，输入「请记住这个测试项目叫星河」。等它回复后，在飞书里完成一次往返。

1. 私聊发送 `/sessions`，选择「手机试用」，确认状态为「电脑操作」。
2. 点「手机接管」，发送「刚才的测试项目叫什么？」。核对卡片上的草稿，点「确认发送」。
3. 收到回复后点「交还电脑」。回到原终端，检查是否能看到这次续问，再继续输入。

还可以发送 `/demo`、`/互动演示`、`/变更演示`。这三个示例不会调用模型，变更演示也不会读取你的仓库。

## 按需开放权限

不加参数的 `start` 只共享会话状态。下面的开关在新建会话时生效，已有会话不会自动获得新权限。

如果只想审查改动，在目标 Git 工作区中运行下面的命令。将脚本路径换成实际安装位置。在飞书选中会话后发送 `/diff`，无需接管。

```bash
~/feishu-claude-bridge/scripts/feishu start --name 代码审查 --diff
```

| 启动参数 | 手机端能力 | 范围 |
| --- | --- | --- |
| `--replies` | 接收新回复，按章节看长文 | 绑定后完成的最终回复，不补发历史 |
| `--control` | 接管、发送短指令、请求中断 | 最多 45 个字符的单行普通文本，草稿 60 秒内确认 |
| `--questions` | 回答标准选择题 | 需要 `--replies --control` 和有效的 `AskUserQuestion` 请求 |
| `--review-edits` | 核对替换片段，允许一次或拒绝 | 同样需要上述两个基础开关，仅支持工作目录内既有普通文件的单处 `Edit` |
| `--diff` | 发送 `/diff` 查看真实 Git 差异 | 启动目录下已跟踪文件的变更，未跟踪文件只计数，可独立只读使用 |

> [!WARNING]
> 回复、问题、路径和代码片段可能包含敏感信息，开启相应功能后会发送到飞书。`--diff` 也会展示启动前和其他人留下的改动。审批卡只处理 Claude Code 实际发出的受支持请求，本机已有的允许规则仍然生效。

手机连续 15 分钟没有控制操作会自动交还。电脑键盘始终可用，请避免两端同时输入。手机不在身边时，可在桥接项目根目录的另一个终端运行以下命令。

```bash
.venv/bin/python -m bridge_v2.control list
./scripts/feishu reclaim '替换为完整会话UUID'
```

`reclaim` 保留查看权限，阻止手机重新接管。`allow-mobile` 恢复接管资格，`revoke` 完全撤销共享。更详细的操作见[控制交接](docs/v2/feishu.md#在电脑和手机之间交接)、[编辑审批](docs/v2/feishu.md#手机回答问题和审核编辑)和[多文件审查](docs/v2/feishu.md#审查多文件变更)。

## 一次确认如何到达原终端

| 容易出错的场景 | 实现 |
| --- | --- |
| 飞书重复投递同一次确认 | [事件处理](bridge_v2/service.py)先在 SQLite 登记事件 ID，再处理操作。无法确定是否已提交时，不自动重发输入。 |
| 手机预览后，电脑已经切换了任务 | [会话控制器](bridge_v2/session.py)核对进程、输入框和回显，[交接逻辑](bridge_v2/handoff.py)让收回控制前的旧授权失效。 |
| 手机还在查看差异，电脑又改了文件 | [变更审查](bridge_v2/review.py)按路径、分区和补丁指纹复核。内容变化时要求刷新，未变化的项保留展开进度。 |

服务重启后要重新发送 `/sessions`。未发出的正文和未确认操作不会恢复。终端状态识别依赖 CLI 版本，遇到无法确认的状态，请回到电脑处理。

## 离线验证

在项目根目录安装开发依赖。单元测试无需飞书、模型凭证或 Claude Code。已有虚拟环境时跳过第一行。

```bash
uv venv --python 3.12
uv pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q -rxX
```

也可以用 `make check` 一起检查代码格式和运行测试。`make clean` 仅清理项目的 Python、pytest、Ruff 和 mypy 缓存。

如果已安装原生 Claude Code、Git 和 tmux，还可以运行两组端到端回放。它们使用临时 HOME、真实 CLI、本地模拟模型和模拟飞书收发端。

```bash
.venv/bin/python -m experiments.feishu_replay
.venv/bin/python -m experiments.interaction_replay
```

第一组检查同会话续问、电脑收回和旧按钮失效。第二组在临时 Git 仓库里实际拒绝一次编辑、允许一次编辑，再检查文件内容和交还后的只读审查。回放不覆盖飞书租户配置、真实模型行为和客户端渲染。

[回放环境与已知限制](docs/v2/feishu.md#先跑离线验收) · [本地回放结果](docs/v2/README.md) · [技术选型](docs/v2/research.md) · [架构与故障处理](docs/v2/design.md)
