# WinMCP Guard

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white)](https://www.microsoft.com/windows)
[![Protocol MCP](https://img.shields.io/badge/MCP-StreamableHTTP%20%2B%20OAuth%202.1-10B981)](https://modelcontextprotocol.io/)
[![License MIT](https://img.shields.io/badge/License-MIT-F59E0B)](LICENSE)

**一个 美妙绝伦、开箱即用的 Windows MCP 桥接与安全守护框架**-------将网页端的AI对话助手鞭策成可以在你电脑上工作的agent

内置 **OAuth 2.1 + PKCE**、**MCP Streamable HTTP**、**12 个核心 Agent 工具**、**workspace 与会话目录热授权**、**四档权限与交互式审批**、**本地控制台和桌面审批窗**、**出站脱敏和超长输出保存**、**Cloudflare Tunnel** 与**托盘熔断**。Windows 和浏览器工具按需启用。`proxy` 模式可连接一个已运行的 MCP 服务。

独立模式不依赖第三方 MCP 服务。网页模型直接连接 WinMCP Guard 的 MCP 端点。

需要注意的是,如果想方便地使用本项目,最好拥有一个自己的域名,否则每次使用都需要一次授权,还是挺麻烦的

---

## 长任务协作

- `task_begin` 建立任务，`task_report` 更新进度。换窗口时，在新会话用 `task_context(Action="resume", TaskId="原任务 ID")` 接续，再按原 ID 汇报。控制台可以复制交接单；关闭旧 MCP 会话不会删掉任务记录。
- 控制台显示任务步骤、工具事件和审批。模型可用 `console_say` 回复。必回消息需要先回复；「暂停 AI」阻止新的执行调用。
- `run_command` 转入后台后，同一会话可用 `manage_task` 读取增量日志或停止进程。换窗不转移后台进程；本机控制台的「实时日志 → 本机命令」可跨会话停止单个进程，暂停或切到严格只读也可用。
- 需要审批时可在控制台或桌面审批窗决定。`run_command` 的审批等待和前台等待共用默认 45 秒的预算。有空余后台槽时，超时后原进程继续运行；审批超时则返回一次性票据，批准后用相同参数重试。

历次发布记录见 [CHANGELOG.md](CHANGELOG.md)。

---

## 核心架构

```text
远程 AI 客户端（Gemini Web Task Mode / Custom Apps / ChatGPT / Claude）
        │  HTTPS（MCP StreamableHTTP + OAuth 2.1 PKCE）
        ▼
Cloudflare Tunnel（支持永久自定义域名 OR 免域名快捷隧道 *.trycloudflare.com）
        │
        ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                     WinMCP Guard（独立完全体 v0.5）                      │
│                                                                         │
│  [1] 内置 OAuth 2.1 授权服务端（RFC 9728 / 8414 / 7591 / 7636 PKCE）     │
│      • PIN 授权页 + IP 爆破限流 + refresh token 轮换与撤销              │
│      • 鉴权优先闸门：未登录请求直接 401（绝不误弹审批）                  │
│                                                                         │
│  [2] workspace 路径策略与审批                                           │
│      • 词法路径 + 最终 NT 路径 + reparse point 检查                     │
│      • 永久 Windows 禁区（.ssh / 浏览器 Cookie / 密钥 / .env）           │
│      • 控制台审批卡片 + 一次性审批票据                                  │
│                                                                         │
│  [3] 12 个核心 Agent 工具 + 可选 Windows/浏览器包                        │
│      • 连续工作与对讲（4）：task_begin / task_report / task_context     │
│        / console_say                                                    │
│      • 文件与办公（6）：read_file / write_file / edit_file /            │
│        find_files / grep_search / context                               │
│      • 命令与后台（2）：run_command / manage_task                       │
│      • Windows 可选（5）：everything_search / gui_state / gui_action /  │
│        run_python / image_view                                          │
│      • 本地浏览器（4）：browser_open / browser_snapshot /               │
│        browser_act / browser_close                                      │
│                                                                         │
│  [4] 出站密钥脱敏盾 + 上下文自动落盘瘦身（Spillover）                    │
│      • 自动擦除私钥 PEM、JWT、常见云/AI Token 及本机 OAuth PIN/令牌      │
│      • 超 16KB 输出脱敏落盘并回传精炼头尾预览，保护网页端长上下文        │
│                                                                         │
│  [5] 本地控制台与系统托盘熔断                                            │
│      • 三重防公网穿透锁（仅本机可访问，公网隧道访问 /ui 直接 403）       │
│      • SSE 实时进度与日志流、耳返纠偏、一键紧急熔断                     │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 为什么做 WinMCP Guard？

- **独立完全体**：不依附外部上游 MCP 服务，不夹带未知黑盒依赖，所有鉴权、工具执行、审批、脱敏与隧道代码全部清晰可读、可控可审计。
- **为 Windows 中文日常开发与办公量身打造**：
  - 命令默认使用 PowerShell 7。显式启用 `agent.allow_windows_powershell_5_1` 后可回退 5.1，工具结果和审计日志会标记回退；
  - `read_file` 零额外依赖即可直读 `.xlsx` 多工作表与 `.pptx` 幻灯片，加上 PDF / `.docx` 覆盖绝大多数办公文件；
  - `run_python` 默认使用 Guard 的 Python 解释器，也可用 `windows.python_executable` 指定其他解释器。
  - `gui_action` 可对 UI Automation 控件执行点击、聚焦和输入。
  - 浏览器包使用独立的 Playwright profile，可保存网站登录状态。
- **顺手与安全兼得**：支持 `turbo`、`guarded_workspace`、`approval_all`、`strict_readonly` 四档模式，控制台可热切换；无论哪一档，敏感禁区拦截、出站脱敏盾、一键紧急熔断永远在线。

---

## 从 v0.4.1 升级

0.5 开发版更换了工具名、配置结构和 OAuth scope，不能直接复用 v0.4.1 的配置或状态。

1. 正常退出旧版。在单独的检出目录安装新版，用下面的 `init` 生成配置和密钥。保留旧目录，不复制旧 `config.local.yaml`、密钥、`state/` 或浏览器 profile。`init` 不会覆盖已有配置。
2. 在新配置中填写 `policy.default_workspace`，按需设置可写目录、隧道和工具包。启动前运行 `check`，确认报告中的 `shell` 为 PowerShell 7，或为已显式配置的 5.1 回退。
3. 在网页端重新注册并授权 MCP 连接，更新保存的协作指令。旧的 `file_read`、`run_shell`、`job_*` 等工具名不再可用。旧 `file_delete`、`file_patch`、`git_checkpoint` 已移除，Shell 删除走独立命令策略，单文件快照不覆盖 Shell 操作或整个仓库。

---

## 60 秒快速上手（Windows）

### 1. 克隆并安装依赖

```powershell
git clone https://github.com/Tookiiiii/win-mcp-guard.git
cd win-mcp-guard
python -m venv .venv
.\.venv\Scripts\pip install -U pip

# 安装完整版（核心 + Windows GUI + Playwright + PDF/DOCX 支持）：
.\.venv\Scripts\pip install -e ".[all]"
.\.venv\Scripts\playwright install chromium
```

### 2. 一键初始化本地配置与随机 OAuth PIN

```powershell
.\.venv\Scripts\win-mcp-guard init
```

该命令会自动在本地生成以下文件（均已加入 `.gitignore`，**不会被 Git 提交**）：
- `config.local.yaml`: workspace、四档模式、Cloudflare Tunnel 模式（模板默认 `quick`，免域名即开即用；也可改 `named` 接自己的域名）
- `secrets.local.json`: 自动生成的强随机 `oauth_admin_pin` 与 256-bit `oauth_jwt_secret`

需要使用 Windows 或浏览器工具时，在 `config.local.yaml` 中打开所需的 `windows.*` 或 `browser.enabled` 开关。

### 3. 本地自检

```powershell
# 纯只读体检（配置、工具面、OAuth 开关、PowerShell）；不会创建 state/secrets
.\.venv\Scripts\win-mcp-guard check --config config.local.yaml
```

### 4. 启动托盘守护并接入 Gemini Web

直接双击项目根目录的 `启动WinMCPGuard.cmd`（停止请双击 `停止WinMCPGuard.cmd`），或在终端运行：

```powershell
.\.venv\Scripts\win-mcp-guard tray --config config.local.yaml
```

托盘默认用 Edge/Chrome 的 `--app` 独立窗口打开本地控制台，登录态保存在 `state/console_profile`；找不到 Chromium 时退回默认浏览器。托盘菜单可以切换四档模式、复制 MCP 地址和 OAuth PIN、打开实时日志窗、重启 Cloudflare 隧道和熔断。在控制台中完成接入：

1. 点击 **「复制 MCP 地址」**（如免域名隧道 `https://xxxx.trycloudflare.com/mcp` 或你的自定义域名 `https://mcp.example.com/mcp`）；
2. 打开 **Gemini Web (`gemini.google.com`)** → **Settings → Connected Apps → Custom Apps → Add custom app**，粘贴 MCP 地址；
3. 跳转到 WinMCP Guard OAuth 授权页后，点击控制台的 **「复制 OAuth 管理员 PIN」** 粘贴确认即可完成配对；
4. 在控制台「接入与指令」页复制协作指令，更新 Gemini 的 Saved Info 或 Gem。换窗时可粘贴控制台的任务交接单，凭原任务 ID 接续。

隧道传输的边界：`named` 隧道下，声明接受 `text/event-stream` 的 `tools/call` 会收到 12 秒心跳；Quick Tunnel 不支持 SSE，只能返回 JSON。单次调用仍应短于反向代理的读超时（Cloudflare 默认 125 秒），长任务用 `run_command` 转后台再轮询。

---

## 12 个核心工具 + 可选包

| 分类 | 工具列表 | 核心能力 |
|---|---|---|
| **连续工作与对讲（4）** | `task_begin` `task_report` `task_context` `console_say` | 持久化任务步骤板、SSE 实时进度与气泡对讲、跨对话交接（`resume`/`checkpoint`/`complete`） |
| **文件与办公（6）** | `read_file` `write_file` `edit_file` `find_files` `grep_search` `context` | 文本/PDF/DOCX/XLSX/PPTX 直读、精确编辑、文件名/内容搜索、workspace 上下文 |
| **命令与后台（2）** | `run_command` `manage_task` | UTF-8 PowerShell、45 秒软超时转后台、后台任务列表/日志/终止 |
| **Windows 可选（5）** | `everything_search` `gui_state` `gui_action` `run_python` `image_view` | Everything 索引、UI Automation、Python 和图片读取。索引结果和图片路径限 workspace、永久白名单及会话授权目录 |
| **本地浏览器（4）** | `browser_open` `browser_snapshot` `browser_act` `browser_close` | Playwright Chromium、命名会话和持久 profile。打开和 `goto` 支持 `http:`、`https:`、`about:`、`data:`。全审批模式下，打开、操作、关闭均需审批。 |

---

## 四档启动模式（控制台可热切换）

| 模式 | `read_file` | 写文件 / 命令 | 越界写入或高危命令 |
|---|---|---|---|
| **`turbo`** | 全盘读取 | 常规写入与命令放行，GUI/Python/浏览器不弹审批 | 文件工具写系统目录仍要审批；敏感禁区与匹配的灾难命令仍拒绝 |
| **`guarded_workspace`**（默认） | 全盘读取 | workspace、永久白名单与本会话授权目录可写 | 越界写入、文件工具写系统目录和匹配的高风险命令需审批 |
| **`approval_all`** | 全盘读取 | **每次写入/命令都审批** | 审批；灾难命令拒绝 |
| **`strict_readonly`** | 全盘读取 | **全部拦截**（无 `manage_task`） | **全部拦截** |

在控制台添加的热授权目录随会话生效，切模式、熔断或会话过期时清空。永久白名单用 `policy.writable_roots` 配置。`policy.system_write_protected_roots` 下的系统目录不可热授权；文件写入只能逐次审批。Shell 仍走独立的命令策略。

### 永不关闭的底层安全红线
1. **文件工具禁区（读写全禁）**：`.ssh`、`.cloudflared`、`.aws`、`.gnupg`、Chrome/Edge/Firefox `User Data` 与 Profiles、`.env`、`secrets.json`、`secrets.local.json`、`config.local.yaml`、`oauth_clients.json`、`oauth_refresh.json`、`oauth_revoked.json`、Windows 注册表 SAM/Config 等路径，经符号链接或 junction 也按最终路径拦截。shell 仍受命令文本策略约束，不能替代 OS 沙箱。
2. **出站密钥脱敏盾**：返回给远端 AI 的文本和 JSON 输出经过正则与精确密钥池双重脱敏，覆盖私钥、JWT、云/AI API Token 和本机 OAuth 密钥。图片和未知二进制不在此范围内。
3. **一键紧急熔断**：控制台左下角或托盘右键点击熔断，立即对所有 MCP 请求返回 `503`、终止已登记的后台和前台命令，并停止 Cloudflare Tunnel 进程树。
4. **本地控制台访问检查**：`/ui` 与 `/api/local/*` 校验请求来自本机。页面从 `/ui#token=…` 获取临时令牌，并换取 HttpOnly cookie 后访问本机 API。

---

## Cloudflare Tunnel 模式说明

在 `config.local.yaml` 的 `tunnel.mode` 中可选：
- `quick`（模板默认）：**零域名开箱即用**，启动时自动拉起 Cloudflare Quick Tunnel 生成 `https://*.trycloudflare.com` 并自动同步给 OAuth 元数据；未提供配置文件时使用 `none`。
- `named`：使用你自己的 Cloudflare 托管域名与本地 `cloudflared-config.yml`，固定长期 URL（如 `https://mcp.yourdomain.com/mcp`）；
- `none`：不托管隧道，自行使用 Nginx / Caddy / Tailscale Funnel 等反向代理转发到 `http://127.0.0.1:8765`。

> **安全免责声明**：赋予任何 AI Agent 本地终端或桌面操作能力都伴随真实的主机级安全风险（尤其是访问不可信网页时的 Prompt Injection 风险）。WinMCP Guard 提供了多层纵深防护（OAuth 2.1 + workspace 路径策略 + 审批 + 出站脱敏 + 一键熔断），但任何用户态程序都不是硬件虚拟化边界。处理不可信外部任务时请保持 `guarded_workspace` 模式审批，分析可疑样本请使用虚拟机或沙箱环境。

---

## 可选 Proxy Gateway 模式

把 `server.mode` 设为 `"proxy"`，并填写 `server.upstream_url`（例如 `http://127.0.0.1:8766/mcp`）。此时 WinMCP Guard 作为独立网关监听 `/mcp`：

- Proxy 将当前模式可用的本机工具与上游的 `tools/list` 合并。同名工具由本机执行，列表显示本机 schema。
- 默认不信任上游自报的 `annotations.readOnlyHint`。只将本机核实的只读工具名填入 `server.upstream_readonly_tools`。其余上游工具以及资源读取、prompt 获取在 `guarded_workspace` 和 `approval_all` 下需审批，`turbo` 下放行，`strict_readonly` 下拒绝。
- `require_upstream_auth` 控制调用前的上游鉴权探测。启用本地 OAuth 时，请求还需要通过本地鉴权。
- Proxy 转发批量 POST、GET SSE 和 DELETE。SSE 按事件处理多行数据并脱敏；熔断后停止转发已有 GET SSE 流的数据。

---

## 运行自动化测试

```powershell
.\.venv\Scripts\pip install -e ".[all,dev]"
.\.venv\Scripts\python -m pytest -v
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
