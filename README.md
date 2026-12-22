# Signal × DeepSeek：Windows 本机桥接

在本机运行的轻量桥接：**DeepSeek 生成内容，signal-cli 负责通过你的 Signal 账号把消息送到手机**。支持：

- **单向推送**：`ask` 让 DeepSeek 写一段内容并发送到手机（默认发到自己的 Note to Self）。
- **双向助手 · Note to Self 全部接管（当前本机已启用）**：`serve` 监听手机同步到 Note to Self 的每一条无前缀文本，发给 DeepSeek，再把带可配置前缀的回答发回。你打字不需要前缀。
- **双向助手 · 独立机器人账号（可选）**：给白名单发件人自动回复，需要第二个机器人 Signal 账号。

这份实现不依赖第三方 Signal 库或 MCP 服务，只使用官方 DeepSeek OpenAI 兼容 HTTP API 和 [AsamK/signal-cli](https://github.com/AsamK/signal-cli) v0.14.11 的 JSON-RPC / SSE 接口。

## 当前本机状态

- 已安装并校验 `runtime/jre-25`（Temurin JRE 25.0.5.1+2）和 `runtime/signal-cli`（v0.14.11）。
- 已创建 `.venv` 并安装 Python 依赖；**141 项自动化测试**与 Ruff 检查全部通过。
- 本机 `.env` 中已配置 DeepSeek API Key（不写入文档或日志），真实 `/models` 鉴权与 `deepseek-flash` 生成已成功。
- 已用手机 Signal 扫码关联账号并把账号写入 `SIGNAL_ACCOUNT`；`.\run.ps1 doctor` 的全部必需项通过。
- 已真实验证 Note to Self：先用 `send --self` 发送了不经过模型的 Signal 链路测试消息，再用 `ask --self` 由 DeepSeek 真实生成并通过 Signal 发送测试问候；两次命令均退出 0，signal-cli 报告发送成功。
- 已真实验证 **Note to Self 全部接管双向链路**：手机发出的无前缀文本被识别为提问，DeepSeek 生成回答并以 `deepseek-harness-work:` 前缀通过 Signal 发回；手机确认收到带前缀回复，服务日志显示仅处理一次、未发生回复循环。
- `.env` 当前设置了 `SIGNAL_SELF_CHAT_ENABLED=true`，助手现在由**系统托盘 GUI 应用**在后台运行：启动后不显示窗口，只在桌面右下角通知区域显示带绿色运行状态点的图标。**默认对话目标是 DSH 工作区 `E:\github\single-cli-msg`，Session 自动跟随最后一个活跃的非空未归档会话**；该选择已保存到本机 `state/chat-target.json`。独立 DeepSeek 仍可通过 `dsh` → `5` 或托盘选择。独立机器人账号的白名单双向模式已实现并通过测试，但本机没有机器人账号，未做真实投递。

## 桌面 UI：右下角托盘图标（推荐入口）

![控制面板预览](docs/ui-preview.png)

**如何启动**

- 直接双击桌面上的 **Signal DeepSeek 助手** 快捷方式；项目根目录也有同一个快捷方式。
- 或在 PowerShell 运行 `.\run-tray.ps1`（使用 `pythonw.exe`，不留下控制台窗口）。
- 快捷方式由 `.\scripts\create-shortcuts.ps1 -Desktop` 创建。项目根目录和当前用户桌面已经创建好。默认没有写入 Windows 启动文件夹。

**默认行为**

- 启动后**只显示右下角通知区域图标，不显示控制窗口，也不占用任务栏按钮**。程序会自动在后台启动 Signal ↔ DeepSeek 助手服务，不需要再打开终端运行 `serve`。
- 图标右下角的小圆点表示服务状态：绿色=运行中，灰色=已停止，琥珀色=正在启动/停止，红色=异常。
- 程序是单实例的：已在托盘运行时再次双击快捷方式，只会提示“已经在右下角系统托盘中运行”。
- 启动时如果 Signal 网络短暂断开，会自动等待并最多重试 2 次（每次间隔约 2.5 秒）；仍失败则图标变红，可在控制面板点“重新启动助手”。

**托盘图标操作**

- 左键单击/双击（默认菜单项）或右键选择 **打开控制面板**：显示控制窗口。
- 右键菜单直接显示当前状态，可 **启动助手 / 停止助手 / 重启助手**、打开 `.env` 配置、打开日志文件夹、退出。
- 控制面板点右上角 **×** 或按 `Esc` **只会隐藏窗口到托盘**，不会停止助手。要彻底停止并退出，请右键托盘图标选择 **退出**；退出会先停止 Signal daemon 再结束 UI 进程。
- 再次打开窗口时仍显示当前真实状态；它由同一个后台服务提供，不是另起一个进程。

**控制面板能做什么**

- 查看服务状态/详情、工作模式、DeepSeek 模型、Signal 账号、机器人回复前缀。
- 查看已处理消息数、对话历史条数（从 SQLite 读取）。
- 在 **对话目标** 卡片选择“独立 DeepSeek 对话”或“DSH 工作区会话”，选择具体工作区和 Session；默认 Session 为“自动 · 最后一个活跃”。
- **停止助手 / 启动助手**、**重启助手**（重新读取 `.env` 配置）。
- **打开配置**（用默认编辑器打开 `.env`）、**日志**（打开 `logs` 文件夹）。
- 顶部橙色区域提醒全部接管模式的隐私边界。若切换到独立机器人模式，提醒会变为蓝色白名单说明。

**需要自动开机/登录启动时**

```powershell
.\scripts\create-shortcuts.ps1 -Desktop -Startup
```

这会把同一个启动器加入当前用户的 Startup 文件夹，下次登录后自动在右下角出现图标。只希望手动启动时不要运行此命令；要取消登录启动，删除 Startup 文件夹中的 `Signal DeepSeek 助手.lnk` 即可。

开发/排查时可运行 `.\run-tray.ps1 -Show` 让窗口启动时可见，或加 `-NoAutostart` 只打开托盘/面板而不启动服务。普通使用请不要加参数。GUI 运行期间不要再启动另一个 `.\run.ps1 serve`，两者会争用同一 Signal 端口。

## 对话目标：独立 DeepSeek 或 DSH 工作区 Session

托盘控制面板的 **对话目标** 卡片提供：

- **对话后端**：`独立 DeepSeek 对话`（原有行为，直接调 DeepSeek API，历史在桥接 SQLite）或 `DSH 工作区会话`。
- **工作区**：当前 DSH 的工作区标题与路径。
- **Session**：`自动 · 最后一个活跃 Session`，或工作区内具体某条 Session（标题、短 ID、运行状态；归档的不列出）。
- **默认值**：没有保存选择时，默认使用当前项目根目录工作区（本机为 `E:\github\single-cli-msg`）的 DSH 会话，Session 自动跟随最近活跃的非空未归档会话。选择会保存到本机 `state/chat-target.json`（未提交）并自动重启助手；显式选择独立 DeepSeek 也会被记住，`dsh:off` 同效。当前本机默认已保存为上述 DSH 工作区。

### 在 Note to Self 里发送 `dsh`，回复序号选择

只要发送 **`dsh`**（不带斜杠、不需要记其它命令），手机会收到编号菜单。之后**只回复数字**即可，仍带 `deepseek-harness-work:` 前缀。菜单由桥接层拦截，不会发送给模型；普通提问照常不需要前缀。

```text
你：dsh
助手：
  DSH 对话控制台（请直接回复序号选择）
  当前对话目标：独立 DeepSeek 对话
  1. 查看当前目标和实际 Session
  2. 切换工作区（会恢复自动跟随最后活跃 Session）
  3. 选择并固定一条具体 Session
  4. 恢复自动跟随最后活跃 Session
  5. 切回独立 DeepSeek 对话
  0. 退出菜单，继续正常聊天
```

- 回复 `2`：列出工作区编号；回复对应序号即切换工作区并把 Session 设为自动最后活跃，然后退出菜单。回复 `0` 取消。
- 回复 `3`：如果当前是独立模式，先列出工作区；选好工作区后列出该工作区未归档 Session 的序号（标题、短 ID、运行中/空白）。回复序号即固定该 Session；回复 `0` 取消。若当前已在 DSH 工作区，直接列当前工作区的 Session。
- 回复 `1` 查看实际目标；回复 `4` 恢复自动跟随；回复 `5` 切回独立 DeepSeek；回复 `0` 退出。无效序号会留在当前菜单并提示范围。
- 菜单状态按对话保存在 SQLite `meta`，重启后仍有效；默认 **5 分钟**过期。过期后发送数字不会触发控制，会按普通消息处理。
- 只有活动菜单等待选择时才拦截数字；平时发送“1”“2”等仍正常送给模型。若菜单等待时发送非数字文本，会取消菜单并把该文本按普通消息处理。
- 切换立即更新正在运行的后端并保存 `state/chat-target.json`，托盘面板检测到变化后同步刷新选择。仅接受现有 Note to Self 所有者/白名单用户。
- 之前的高级快捷命令（`dsh:status`、`dsh:workspaces`、`dsh:use ...`、`dsh:sessions`、`dsh:session ...`、`dsh:auto`、`dsh:off`、`dsh:help`）保留兼容，但日常不必记；推荐只记 `dsh`。

DSH 模式链路：

```text
手机 Note to Self（无前缀正文）
  → Signal 桥接（前缀防环、去重、旧笔记过滤保持不变）
  → 本机回环 DSH Host 适配器（Bearer token）
  → 工作区 Session（auto 每次解析最近更新的非空未归档 Session）
  → 该 Session 原有上下文、模型、agent preset、工具与权限
  → 只提取本轮最终 assistant 文本
  → deepseek-harness-work: 前缀 → Note to Self
```

- DSH 模式不再使用桥接 SQLite 的聊天历史，也不把回答重复存进桥接历史；**DSH Session 日志是唯一历史**。SQLite 只保留 Signal 去重/路由。手机消息会出现在桌面 DSH 的同一 Session。
- 用 `queue` 投递：若 Session 正忙，先等当前任务结束，再取空闲游标提交手机消息，避免把桌面别的轮次输出发给手机。只回传最终可见文本，不转发思考、工具调用和中间事件。
- 工具审批/用户提问（`input-required`）会在手机提示去桌面处理，不会自动批准；超时也会提示任务可能仍在桌面运行。
- 仍需原有全部接管所有者/白名单与防环；消息和最终回答会进入 DSH Session 日志，并由该 Session 的模型处理。

### DSH Host 适配插件

源码在 [dsh_adapter](dsh_adapter)，已通过 DSH Plugin Manager 作为本地目录安装到当前 desktop profile（`@local/dsh-signal-bridge-adapter`），即时生效且重启后保留。换机器可在 DSH Plugins 页面添加本地目录 `dsh_adapter`。

- 只绑定 `127.0.0.1:18766`；每次激活生成随机 256 位令牌写入 `state/dsh-adapter.token`（忽略提交）。Python 通过 `Authorization: Bearer` 访问，不要分享该文件。
- 插件使用 DSH 现有 `workspaceController`、`sessionController`、`sessionQuery`，不直接写 Session JSONL，也不需要浏览器 Cookie/启动令牌。
- 回环接口：`GET /v1/health`、`GET /v1/targets`、`POST /v1/prompt`、`POST /v1/create-session`。设置项见 `.env.example` 的 `DSH_ADAPTER_URL` / `DSH_ADAPTER_TOKEN_FILE` / `DSH_REQUEST_TIMEOUT_SECONDS`。
- 若显示“DSH 适配器不可用”：确认 DSH 运行、插件启用后点“刷新列表”；仍可切回独立 DeepSeek。不要把适配器端口暴露到局域网/公网。

## 工作方式

```text
单向推送（ask）
  提示词 → DeepSeek API → 最终文本 → signal-cli send → Signal 网络 → 手机

双向助手：Note to Self 全部接管（当前配置）
  手机 Note to Self（用户输入无前缀）
      → Signal 同步给已关联的 signal-cli daemon（仅 127.0.0.1）
      → SSE 事件中的 syncMessage.sentMessage，目标是自己的账号
      → 过滤启用前旧笔记、带前缀的机器人输出、发给别人的同步消息
      → DeepSeek API（仅正文与历史）
      → 给每段回答加可配置前缀 → JSON-RPC noteToSelf → Signal → 手机

双向助手：独立机器人账号（可选）
  手机 → 机器人账号 → signal-cli daemon → 白名单 → DeepSeek API
       → JSON-RPC send → 回到原发件人手机
```

**安全边界**：Signal 的端到端加密到本机 signal-cli 为止。桥接程序把要处理的消息正文和历史上下文以明文发送给 DeepSeek API，因此 DeepSeek 云端可见这些内容。在 **self-chat 全部接管** 模式下，你在 Note to Self 发出的每一条新的无前缀文本都会成为提示词，包括私人笔记；请勿在这个 Note to Self 中写不想交给 DeepSeek 或记密码等内容。它不会读取或转发附件；普通私聊、群消息、发给他人的同步消息、编辑和回应不会进入模型。模型没有工具调用权限，不能自行选择收件人：self-chat 模式只能发回自己的 Note to Self，机器人模式只能回复白名单原发件人。

## 开始使用

以下命令都在项目根目录的 PowerShell 中执行。当前环境是 `E:\github\single-cli-msg`。

### 0. 如需重装或迁移到另一台 Windows

项目已经准备好了，直接看第 1 步。要在新目录或另一台 Windows 10/11 x64 重建：

```powershell
.\setup.ps1
```

它会下载并 SHA-256 校验固定版本的 Temurin JRE 25 和 signal-cli 0.14.11，解压到 `runtime\`，创建 `.venv` 并安装依赖。需要本机已有 Python 3.10+、`curl.exe` 和 `tar.exe`。它不会询问或保存任何 API Key、Signal 验证码。

### 1. 填写 DeepSeek API Key

在 [DeepSeek 开放平台](https://platform.deepseek.com/api_keys) 创建 API Key，然后用编辑器打开当前项目的 `.env`（已被 git 忽略），只填入这一项：

```dotenv
DEEPSEEK_API_KEY=sk-你的真实key
```

不要把 Key 发到聊天、贴在 issue、提交到 Git 或通过 Signal 发送。`.env` 的其余默认值暂时不用改。也可用系统环境变量提供 Key，环境变量优先于 `.env`。

先不关联 Signal，也可以单独验证 DeepSeek：

```powershell
.\run.ps1 ask --dry-run "用三句话说明你为什么适合做手机助理"
.\run.ps1 doctor --online
```

`--dry-run` 只调用 DeepSeek 并在当前终端打印回答；`doctor --online` 只请求鉴权用的 `/models`，不会生成收费回复。当前代码默认 `DEEPSEEK_MODEL=deepseek-flash`、关闭思考模式；这是为了手机聊天响应更快。高质量摘要可在 `.env` 设 `DEEPSEEK_THINKING=enabled`，并用 `DEEPSEEK_REASONING_EFFORT` 选 `low` / `high` / `max`，但会更慢、消耗更多 token。

### 2. 用手机 Signal 扫码关联

```powershell
.\run.ps1 link
```

终端会调用 signal-cli 生成关联二维码（默认保存为 `state\signal-link.qr.png`），在 Windows 桌面会话中自动用默认图片查看器打开，并等待你确认。若窗口没有弹出，可手动打开终端打印的路径；服务器/无桌面终端可加 `--no-open` 只保存图片。

1. 在手机 Signal 打开 **设置 → 已关联的设备 → 关联新设备**（不同版本文字可能略有不同）。
2. 用手机扫描终端给出的二维码图片。
3. 终端显示“Signal 账号关联成功”后，运行：

```powershell
.\run.ps1 accounts
```

把输出的账号（带 `+` 国家码的手机号，或 ACI UUID）填入 `.env` 的 `SIGNAL_ACCOUNT=`。

说明：

- 二维码是临时的敏感凭据，不要分享或截图外传；`link` 成功后助手会删除该 PNG，取消或失败也会清理。
- 这是在既有 Signal 账号上增加一台名为 `deepseek-bridge` 的从设备，不需要把手机恢复出厂或卸载 Signal。Signal-cli 数据保存在 `state\signal-cli\`，是账号密钥，必须像密码一样保护，不要上传或共享。
- 手机必须保持安装并登录 Signal。若关联超时或失败，重新运行 `.\run.ps1 link`。
- 当前个人账号已用于 Note to Self 全部接管双向模式。若改用独立机器人 Signal 账号，需要让机器人凭据进入独立的数据目录，并关闭 self-chat 模式；见下方两种双向模式说明。不要用同一个账号同时运行两种 `serve`。

### 3. 先验证 Signal 链路，再接 DeepSeek

默认 `SIGNAL_SEND_MODE=note_to_self`，发送到你自己的 Note to Self：

```powershell
.\run.ps1 doctor
.\run.ps1 send --self "Signal 链路测试"
.\run.ps1 ask --self "给我一句简短的今日提醒"
```

`send` 完全绕过 DeepSeek；`ask` 先调用 DeepSeek 再把回答发出去。第一次成功收到后，单向推送就完成了。之后可以直接用 `ask`：

```powershell
.\run.ps1 ask "把这句话翻译成自然的英文：今天专注完成最重要的一件事。"
```

不带 `--self` 时按 `.env` 的 `SIGNAL_SEND_MODE` 决定目标。也可以临时指定 `--to "+86138..."`。提示词较长或包含复杂引号时，可以从标准输入读取：`Get-Content .\prompt.txt -Raw -Encoding UTF8 | .\run.ps1 ask --self -`。

## 双向助手模式一：Note to Self 全部接管（当前已启用）

不需要第二个 Signal 账号。当前 `.env` 中已设置：

```dotenv
SIGNAL_SELF_CHAT_ENABLED=true
SIGNAL_SELF_CHAT_PREFIX=deepseek-harness-work:
```

当前由托盘 GUI 在后台运行；如果从终端手动启动，请先退出托盘应用，再运行：

```powershell
.\run.ps1 serve
```

看到“Note to Self 全部接管模式已启动”后，直接用手机在 Note to Self 输入并发送普通文字，不需要任何前缀。例如发送“帮我列三条今天的优先事项”。DeepSeek 的每条回复会显示为：

```text
deepseek-harness-work: 好的，今天建议优先……
```

规则与取舍：

- **全部接管**：手机在 Note to Self 发给自己的每一条新的无前缀纯文本都会作为提问发送给 DeepSeek。普通提醒、随手记的私人内容也会被处理并发送给云端；如果 Note to Self 还用于私人笔记，请改用独立机器人模式，或关闭 self-chat。
- 前缀只加在**机器人回复**上：包括错误提示和切分后的每一段；用户输入不加前缀。`SIGNAL_SELF_CHAT_PREFIX` 可自定义（默认 `deepseek-harness-work:`，非空、单行、最多 64 字符）；修改后重启 `serve`。`SIGNAL_MAX_REPLY_CHARS` 包含前缀与正文的总长度。
- **防环**：任何同步消息只要正文以配置的前缀开头，就被视为保留的机器人输出，不再调用 DeepSeek。因此即使 Signal 把机器人的回复同步回 signal-cli，也不会形成自己回复自己的循环。不要把该前缀用于正常提问，这类消息会被有意忽略。
- **只处理自己的 Note to Self**：真实抓包显示手机发出后会以 `syncMessage.sentMessage` 到达，带有 `destination`/`destinationNumber`/`destinationUuid` 和 `message`。桥接要求目标是自己账号，然后取 `message` 和 `timestamp`；发给你其他联系人的同步消息即使以该前缀开头也不会被处理。
- **旧笔记不补发**：首次以 self-chat 启动时会记录启用时间水印，并持久化到 `state\bridge.sqlite3` 的 `meta` 表；服务器暂存的此前旧笔记即使之后才同步到本机也不会成为提问。重启不会重置水印。启用后、服务离线期间收到的新笔记在恢复后仍可能被处理。
- 只处理有文字的普通发送；群聊、仅附件、贴纸、编辑、回应、删除、已读/联系人同步等不会调用模型；带文字消息中的附件也不会被读取或上传。
- 历史和去重沿用同一套 SQLite：每个自己的账号一个会话，带最近 `SIGNAL_HISTORY_MESSAGES` 条历史；保存的是无前缀的用户原文和 DeepSeek 原始回答，显示前缀不存入历史、不回传给模型。超长回答会给每一段加前缀后再发。
- 回复经 JSON-RPC `send` 的 `noteToSelf: true` 发出；本机已用真实手机验证了接收、DeepSeek 生成、带前缀发回且仅处理一次。按 `Ctrl+C` 停止服务并关闭它启动的 signal-cli daemon；电脑休眠/关机或终端关闭时不会回复。

## 双向助手模式二：独立机器人账号（可选，需要第二账号）

如果要让助手以另一个 Signal 身份出现、只回复白名单联系人且不影响你的私人 Note to Self，需要**独立的机器人 Signal 账号**（第二个号码/小号，或前文的无号码 Signal Login 账号）以及你自己的手机号。使用此模式前，必须先在 `.env` 中设置 `SIGNAL_SELF_CHAT_ENABLED=false`，否则会按上面的全部接管模式运行。

1. 让 signal-cli 关联/登录机器人账号，使 `.\run.ps1 accounts` 能列出它。若只有一个 Signal 账号，可跳过这一节；单向 `ask` 已经可用。
2. 编辑 `.env`：

```dotenv
SIGNAL_SELF_CHAT_ENABLED=false
SIGNAL_ACCOUNT=+86机器人的Signal账号
SIGNAL_SEND_MODE=recipient
SIGNAL_RECIPIENT=+86你的手机号
SIGNAL_ALLOWED_SENDERS=+86你的手机号
```

3. 运行：

```powershell
.\run.ps1 doctor
.\run.ps1 serve
```

用你自己的手机 Signal 给**机器人账号**发消息，终端日志会显示收到白名单消息并回复。按 `Ctrl+C` 停止，助手会关闭自己启动的 signal-cli daemon。

白名单与回信规则：

- `SIGNAL_ALLOWED_SENDERS` 只填你自己的手机号或 ACI，可逗号分隔多个；**不要填机器人自己的账号**。空列表会直接拒绝启动 `serve`。
- 建议先用 `.\run.ps1 send --to "+86你的手机号" "机器人测试"` 确认机器人能主动发给你。
- 回信优先使用发件人的 ACI（`sourceUuid`），手机号隐私设置隐藏了 `sourceNumber` 时仍可用。如果白名单只填手机号却不匹配，查看 `serve` 的“忽略白名单外的 Signal 发件人”日志，把其中的 ACI 加进白名单；不要放开发件人限制。
- `serve` 只处理一对一的文本消息。群聊、陌生人、附件/表情回应、正在输入、已读回执、编辑、通话以及从机器人账号自身发出的同步消息都不会调用 DeepSeek。带文字的正常消息即使附带文件，也只处理文字，不读取附件。
- 回复有历史上下文，默认每个发件人保留最近 12 条消息（用户和助手合计）发给 DeepSeek；历史保存在 `state\bridge.sqlite3` 的明文 SQLite 中，不发送到 Signal 以外。可用 `SIGNAL_HISTORY_MESSAGES=0` 关闭上下文，或调小条数。
- 超长回答在发送前按 `SIGNAL_MAX_REPLY_CHARS`（默认 1500 字符）优先在段落/句子边界切分成多条 Signal。Signal 只显示最终回答，不显示 DeepSeek 的思考过程。
- 每个入站消息用“账号 + 发件人 + 时间戳”持久化去重，SSE 重连或程序重启不会重复回答。这是至多一次语义：在极端的“已标记处理、尚未发出”瞬间崩溃可能丢一条回复，但不会重复轰炸手机。DeepSeek 失败时默认给白名单用户发一条简短错误提示并记录日志；将 `SIGNAL_SEND_ERROR_REPLIES=false` 可关闭错误提示。

### 让推送/助手自动运行

`serve` 需要保持终端或后台进程运行；电脑休眠、关机或进程退出时不会回复（消息由 Signal 服务器暂存，恢复运行后通常可继续收到）。需要长期在线时，更稳妥的是放在不休眠的 Windows 主机或 Linux VPS 上。

可以在 Windows 任务计划程序中定时执行单向推送。例如每天 08:00 让 DeepSeek 生成今日提醒，新建任务时：

- 程序：`powershell.exe`
- 参数：`-NoProfile -ExecutionPolicy Bypass -File "E:\github\single-cli-msg\run.ps1" ask "给我三条今天值得专注的事情"`
- 起始于：`E:\github\single-cli-msg`
- 选择“仅在用户登录时运行”，并确认该账号能访问项目下的 `.env` 和 `state\signal-cli`。

日常使用推荐托盘 GUI：它本身就是后台进程并可通过 `scripts\create-shortcuts.ps1 -Startup` 配置登录启动。命令行 `serve` 主要用于开发排查，不作为 Windows Service 注册。

## 命令一览

所有命令都通过 `.\run.ps1 <命令>` 执行。若 PowerShell 执行策略不允许脚本，可改用 `.\signal-deepseek.cmd <命令>`（功能相同）。`python -m signal_deepseek <命令>` 也可在激活 `.venv` 后直接使用。

| 命令 | 作用 |
| --- | --- |
| `link [--name NAME] [--wait SECONDS] [--no-open]` | 启动 signal-cli 关联流程，生成临时二维码 PNG 并自动打开，等待手机扫码；`--wait` 设置最长等待秒数（1–3600，默认一直等），`--no-open` 禁止自动打开图片 |
| `accounts` | 列出 signal-cli 数据目录中的本地账号 |
| `doctor [--online]` | 检查 Python、JRE、signal-cli、配置、本地账号；`--online` 额外验证 DeepSeek Key 与网络 |
| `send [--self\|--to RECIPIENT] [文本或 -]` | 不经过 DeepSeek，直接发送 Signal 测试消息 |
| `ask [--self\|--to RECIPIENT] [--dry-run] [提示词或 -]` | 调用 DeepSeek；默认发送到 Signal，`--dry-run` 只打印 |
| `serve` | 启动双向助手：管理本机 signal-cli daemon、订阅 SSE；`SIGNAL_SELF_CHAT_ENABLED=true` 时为 Note to Self 全部接管，否则为独立机器人白名单模式 |

提示词省略或写 `-` 时从标准输入读取，适合任务计划程序或管道。`--self` 和 `--to` 只覆盖当次目标，不改 `.env`。

## `.env` 配置参考

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 空 | 必填，DeepSeek 开放平台 API Key；只在 `.env` 或系统环境变量中保存 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容 API 根地址；客户端请求 `/chat/completions` 和 `/models` |
| `DEEPSEEK_MODEL` | `deepseek-flash` | 当前文档列出的模型为 `deepseek-flash`、`deepseek-v4-pro`，以官方为准 |
| `DEEPSEEK_THINKING` | `disabled` | `disabled` 响应更快；`enabled` 打开思考模式（默认 effort=high），只把最终 `content` 发回 Signal |
| `DEEPSEEK_REASONING_EFFORT` | `high` | 仅思考模式有效，`low` / `high` / `max` |
| `DEEPSEEK_TIMEOUT_SECONDS` | `90` | 请求读取超时，1–600 秒 |
| `DEEPSEEK_MAX_TOKENS` | `1200` | 单次回答最大生成 token；开启思考时可调大，费用按官方 token 计费 |
| `SIGNAL_ACCOUNT` | 空 | 发送所用 Signal 账号：带国家码手机号或 ACI |
| `SIGNAL_SEND_MODE` | `note_to_self` | `ask`/`send` 的默认目标：`note_to_self` 发给自己；`recipient` 发给 `SIGNAL_RECIPIENT`。独立机器人 `serve` 要求 `recipient`；self-chat 模式不受此限制 |
| `SIGNAL_RECIPIENT` | 空 | recipient 模式的收件人手机号；独立机器人 `serve` 启动时要求设置，实际回信给白名单中的原发件人；self-chat 不需要 |
| `SIGNAL_ALLOWED_SENDERS` | 空 | **独立机器人** serve 模式的白名单，逗号分隔手机号/ACI；空则拒绝启动该模式。self-chat 模式不使用它 |
| `SIGNAL_SELF_CHAT_ENABLED` | `false` | `true` 开启 Note to Self 全部接管双向模式（当前本机 `.env` 为 `true`）。所有新的无前缀 Note to Self 文本都会发送给 DeepSeek |
| `SIGNAL_SELF_CHAT_PREFIX` | `deepseek-harness-work:` | 仅 self-chat 模式：加在每条机器人回复前的可配置标记，也用于识别并忽略同步回来的机器人输出；非空、单行、不超过 64 字符 |
| `SIGNAL_DATA_DIR` | `state/signal-cli` | signal-cli 账号数据、私钥和会话存储目录 |
| `SIGNAL_RPC_PORT` | `18765` | 本机 signal-cli HTTP RPC/SSE 端口，仅绑定 `127.0.0.1`；被占用时换一个 1024–65535 的端口 |
| `SIGNAL_DAEMON_START_TIMEOUT` | `45` | 等待 daemon 健康检查超时秒数 |
| `SIGNAL_MAX_REPLY_CHARS` | `1500` | 每条发出的 Signal 文本上限，100–8000；超出自动切分 |
| `SIGNAL_HISTORY_MESSAGES` | `12` | 每个会话带给 DeepSeek 的历史消息条数（user/assistant 分别计数），0–100 |
| `SIGNAL_SYSTEM_PROMPT` | 内置中文助理提示 | 可覆盖 DeepSeek 的系统提示词 |
| `SIGNAL_ERROR_REPLY` | 内置简短中文提示 | DeepSeek 失败时发给用户的文字 |
| `SIGNAL_SEND_ERROR_REPLIES` | `true` | 是否发送上面的错误提示 |
| `SIGNAL_STATE_DB` | `state/bridge.sqlite3` | 历史与去重 SQLite 数据库 |
| `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR`；桥接日志不打印消息正文或 API Key |

相对路径以项目根目录为基准，不依赖当前工作目录。进程环境变量优先于 `.env`。修改配置后重新运行对应命令；`serve` 需要重启才生效。

## 文件结构

```text
signal_deepseek/
  config.py       从 .env/环境变量读取并校验配置
  deepseek.py     DeepSeek Chat Completions + /models 鉴权检查
  signal_cli.py   signal-cli 启动、CLI send、HTTP JSON-RPC、SSE、链接二维码
  dsh_bridge.py   对话目标持久化、DSH 回环适配客户端、DSH Session 聊天后端
  bridge.py       入站过滤、白名单、去重、历史、分段与错误处理
  store.py        SQLite 历史和已处理消息
  runtime.py      定位/校验固定版本 JRE 与 signal-cli，直接启动可终止的 JVM
  service.py      后台助手服务：线程安全的启动/停止/错误状态，CLI 与 GUI 共用
  cli.py          命令行入口
  gui.py          Windows 托盘应用 + Tkinter 隐藏式控制面板
  ui_icon.py      程序化生成应用图标与运行/停止/错误状态徽标
tests/            单元测试和真实本机回环 HTTP/SSE 集成测试
scripts/
  install-runtime.ps1   固定版本下载、SHA-256 校验、解压
  test.ps1              在 .venv 中运行 pytest
  create-shortcuts.ps1  创建项目/桌面/登录启动快捷方式
setup.ps1         运行时 + 虚拟环境 + 依赖安装
run.ps1           命令行入口，自动使用项目 .venv
run-tray.ps1      启动托盘 UI（pythonw，无控制台窗口）
run_tray.py       快捷方式实际执行的入口脚本
signal-deepseek.cmd  cmd.exe 备用入口
Signal DeepSeek 助手.lnk  项目内托盘启动快捷方式
assets/           app.ico / app.png 应用与托盘图标
docs/             UI 预览图等文档资源
dsh_adapter/      DSH Host-only 本地适配插件
.env.example      配置模板；.env 是本机实际配置（忽略提交）
runtime/          已安装的 JRE/signal-cli 与校验过的下载缓存（忽略提交）
state/            Signal 账号密钥、SQLite 历史/去重数据库、临时二维码（忽略提交）
logs/             signal-cli daemon 日志（忽略提交）
```

## 故障排查与维护

- **先运行 `.\run.ps1 doctor --online`**：它会区分运行时、Key、Signal 本地账号、白名单或 self-chat 配置问题。诊断只显示 Key 是否配置，不输出 Key 内容。
- **`signal-cli daemon 启动失败`**：查看终端提示和 `logs\signal-cli.log`。常见原因是 Signal 账号尚未完成 `link`、`SIGNAL_ACCOUNT` 写错，或账号被移除/停用。doctor 的本地账号列表可帮助核对。
- **端口被占用**：修改 `.env` 的 `SIGNAL_RPC_PORT`，两个使用同一端口的 `serve` 不能同时运行。正常退出会关闭子进程；若终端被强制杀掉后端口仍占用，检查残留的 `java.exe` 并确认它属于本项目后再结束。
- **托盘图标/界面问题**：从托盘菜单打开控制面板，或查看 `logs\app.log`。停止/启动/重启操作会写入该日志（不含消息正文和 API Key）。确认没有命令行 `serve` 同时占用端口；确认只有一个托盘实例（重复启动会提示）。若登录后没看到图标，请在桌面右下角溢出区或“选择哪些图标显示在任务栏上”中确认。
- **本机通过代理上网 / `chat.signal.org` 连接超时**：Python 的 DeepSeek 请求由 `requests` 自动使用标准代理环境变量；signal-cli 的 JVM 默认不读取这些变量，本项目会把 `SIGNAL_PROXY_URL`（优先）或 `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY` 转为 JVM 代理参数。当前开发机的 `chat.signal.org:443` 直连超时，加入代理后真实 `link` 已能生成二维码。需要显式指定时，在启动 `run.ps1` 的 PowerShell 会话中设置环境变量（不是写进 `.env`），例如 `$env:SIGNAL_PROXY_URL='http://127.0.0.1:10551'`。出于安全考虑，不支持在代理地址中内嵌用户名/密码（会给出明确错误，避免把凭据放入 Java 进程命令行）；请使用无认证的本地代理。
- **Signal 返回不信任身份/限流/CAPTCHA**：发送命令的错误会带退出码提示。身份密钥变化先在手机核对；限流时降低自动化频率，不要用重试风暴绕过。Signal-cli 是非官方客户端，自动发送频率过高可能被服务端限制。
- **长时间运行**：signal-cli 需要保持较新版本，项目 README 提醒落后超过两个月可能失效。本项目固定并校验了当前测试版本；升级时同步修改 `scripts/install-runtime.ps1`、`signal_deepseek/__init__.py` 和版本断言，再重新运行 setup 和测试。
- **不想让某些内容进入云端**：不要把敏感私人内容交给该助手；DeepSeek 会收到要处理的文字及按配置附带的历史。self-chat 全部接管模式下每一条新的无前缀 Note to Self 文本都会进入 DeepSeek；若只想偶尔使用，请改用独立机器人模式或停止 `serve`。不要擅自把白名单扩大到其他联系人。
- **费用与超时**：DeepSeek 按 token 计费；`DEEPSEEK_THINKING=disabled` 和较小的 `DEEPSEEK_MAX_TOKENS` 可控制普通聊天的成本与延迟。超时/错误不会无限重试。

## 测试

```powershell
.\scripts\test.ps1
```

自动化测试不访问真实 DeepSeek、不发送真实 Signal 消息，共 141 项。新增 `dsh` 编号菜单、数字选择工作区、选择并固定 Session、自动/独立切换、无效序号留在菜单、0 取消、普通数字不误拦截、菜单过期与持久化测试；高级 `dsh:` 命令兼容测试保留。另已对真实 DSH 适配器走通：`dsh` → `2` → 选工作区 → `dsh` → `3` → 按序号固定测试 Session → `4` 自动 → `5` 回到独立 DeepSeek。独立机器人模式仍需第二账号真实联调。
