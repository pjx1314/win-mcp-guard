# Changelog

## Unreleased

- 独立版 MCP 增加 `2025-11-25` 协商。缺省或未知版本改用 `2025-11-25`。缺省响应改为 JSON，移除 GET SSE 保活；named 隧道下，接受 `text/event-stream` 的 `tools/call` 仍按 12 秒发送心跳，避免代理读超时。Quick Tunnel 不支持 SSE，保持 JSON。
- 桌面审批窗只走回环，显式忽略系统代理；本地连接中断时保留窗口并继续重试，票据已处理才关闭。
- 托盘恢复 Edge/Chrome `--app` 独立控制台窗与独立 profile、四态图标、模式切换、复制地址/PIN、实时日志窗和隧道重启。`pythonw` 启动不再安装 uvicorn 默认日志；退出先让 Uvicorn 有界收尾，再停 cloudflared 和命令。
- 默认注册 12 个工具。Windows 和浏览器工具按需启用。移除专用补丁、删除、目录树、Git 快照、Toast 和机器画像工具。
- 文件接口改用 `read_file`、`write_file`、`edit_file`、`grep_search`，新增按文件名分页的 `find_files`。新增字节偏移续读和写前快照。覆盖或追加已有文件需显式指定。
- `run_command` 默认使用 PowerShell 7，现场审批和前台等待共用预算。执行超时且有后台名额时，原进程继续。`manage_task` 合并后台命令的查看、增量日志和停止操作。显式回退 5.1 时，所有执行路径都返回警告并写入审计。
- 默认等待审批 45 秒，超时返回一次性票据。目录热授权限本会话。`strict_readonly` 不注册 Shell 工具；本机控制台仍可查看和停止单个进程。
- 任务交接按任务存档，关闭 MCP 会话不删除任务，新会话用原 ID 接续。控制台登录改用 URL 片段传递 token，消息和审批按会话显示。托盘通过默认浏览器打开控制台。
- Proxy 同名工具使用本机 schema。上游只读信任由本机配置，资源读取和 prompt 获取加入审批。批量请求按条处理，SSE 按事件脱敏，熔断会停止转发已连接的 GET SSE。移除 Local Shell MCP 托管和任意路径转发。
- OAuth scope 改为 `agent`。新增撤销端点，access token 撤销记录跨重启生效，refresh token 持久化时仅保存哈希。
- `check` 改为只读，不再创建状态或查询 Everything。统一测试平台按 core、windows、browser、pwsh 和 e2e 标记组织用例。
- 文件工具增加最终路径与硬链接检查。前台命令清理已结束任务的日志，会话过期时清理后台命令。熔断增加停止已登记的前台命令。

## v0.4.1 (2026-12-09)

### 新增：真·双向实时对讲、硬刹车急停与防沉默催促
- **新增免审对讲工具 `console_say`**（内置工具扩充至 30 项）：AI 可随时在本地桌面控制台以 Gemini 气泡形式直接向用户说话、答疑、确认细节或响应插话，无需等到网页端整轮循环结束。
- **必回对话闸门（Reply-Gate）**：控制台默认以「必回对话」模式发消息；下次 AI 尝试调用业务执行工具时先暂缓一次，强制其先用 `console_say` 正面回应用户后自动解锁放行（仍保留「静默附带」非阻断模式可选）。
- **硬刹车急停（Pause-Gate）**：支持在控制台顶栏/底部一键「暂停 AI / 恢复执行」，并自动识别“停下来/暂停/别做了/stop”等叫停意图立即锁定全部执行类工具（文件/命令/Python/GUI/浏览器），迫使网页端 AI 立刻停手并在控制台与网页主框开口回应，直至用户手动点击恢复。
- **4 步防沉默提醒（Nudge）**：AI 连续静默执行 4 次业务工具未汇报或说话时，自动在返回中附带 1 行轻量提醒，引导其主动同步进展。
- **速度与省轮次优化**：
  - 普通「必回对话」遇到超大 `file_write`/`file_patch`（≥ 2000 字符）时先放行落盘，在紧接着的下一步再触发回复闸门，避免打断长文本生成重算；
  - `file_read` 正式支持 `paths: [...]` 单次批量读取最多 20 个文件（逐条严格过禁区校验）；
  - 精简 30 项工具 JSON Schema 体积并在默认协议中强约束“大文件用 `run_python` 原地处理、少往返”。
- **控制台体验与青色四芒星视觉精修**：
  - 右侧升级为上旧下新的 Gemini 风格双向聊天气泡流 + 顶部急刹车横幅与一键恢复按钮；
  - 左侧任务记录支持悬停单条 `×` 删除与一键「清空已完成」；
  - 全站升级暗/亮主题透明轨道纤细滚动条（彻底告别原生白条）；
  - 「网页端 Gemini 全局协作指令」改为可直接编辑、保存并实时注入 MCP `initialize.instructions`（支持一键恢复默认）；
  - 全套换装超采样**青色四芒星**图标（`/favicon.ico` + `/ui/icon.png` + Web Manifest + 控制台品牌标 + AI 气泡星 + OAuth 页 + 四态系统托盘图标）；
  - 修复托盘点击「退出 WinMCP Guard」时因 `pystray` 回调与 SSE 长连接互等导致的进程滞留问题，并补齐 `Stop-WinMCPGuard.ps1` 对 `cloudflared-config.local.yml` 的清理；
  - 全量单元测试扩充至 **31 / 31 passed**。

---

## v0.4.0 (2026-12-08)

### 新增：网页端长任务连续工作 & 边做边汇报引擎
- **持久化任务板与跨窗口交接工具**（新增 `task_begin`、`task_report`、`task_context`，内置工具扩充至 29 项，均免审批弹窗）：
  - 支持记录总目标、有序步骤清单（`pending` / `in_progress` / `done` / `blocked` / `skipped`）、实时焦点（`focus`）、阶段性中文进度汇报、已验证事实、已排除弯路与涉及文件；
  - 持久化至 `state/tasks/tasks_state.json` 并同步维护可读交接快照 `state/tasks/active_handoff.md`；
  - 新对话或断线重连后调用 `task_context(action="resume")`（或在 `machine_profile` 自动感知活跃任务提示）即可 3 秒恢复高密度现场工作记忆。
- **上下文瘦身与大输出自动落盘（Spillover）**：
  - 大对象切换紧凑 JSON 序列化以节省网页端上下文 token；
  - 单次工具返回超过 `redactor.inline_spillover_chars`（默认 `16,000` 字符）时，先经过出站密钥脱敏再自动落盘至 `state/spillover/`，仅向模型回传头尾精炼预览与落盘路径，支持按需 `file_read(start_line, end_line)` / `file_grep` 精准回查。
- **MCP 协议协作引导与双向“实时耳返”纠偏**：
  - 在 MCP `initialize` 响应下发 `instructions` 连续工作协作约束，并在控制台「接入与指令」提供一键复制的中文 Prompt；
  - 在桌面控制台底部输入框发送纠偏留言后，会在 Gemini 下一次调用任意 MCP 工具时自动附带 `_console_user_notes` 投递，并在时间线上实时更新送达状态。

### 新增：仿 Gemini 桌面端暗/亮双主题本地控制台
- **现代化桌面交互体验**：
  - 新增本机托管 Web 控制台（`/ui` + `/api/local/*` + `/api/local/events` SSE 实时流），启动时通过独立隔离 Profile 的 Edge/Chrome `--app` 无地址栏窗口打开（经典 Tk 日志窗保留在托盘备选菜单）；
  - 支持暗/亮双主题一键切换与零闪屏加载、星云径向光晕、可折叠历史任务侧栏、悬浮圆角大胶囊输入框、分段胶囊模式切换器、长任务步骤与实时汇报双栏工作台、实时活动过滤、可视化热授权目录管理（支持拉起 Windows 原生文件夹选择器）及 390px 窄屏响应式侧挂；
  - 同步升级 OAuth 2.1 授权页与根状态页，统一全产品暗/亮自适应视觉语言。
- **安全与审批联动**：
  - 本机控制台采用**三重防公网穿透锁**（拒绝 Cloudflare/代理转发头 + 强制本机 Host + 256-bit 内存随机令牌换 `HttpOnly` Cookie，并自动加入脱敏库），公网隧道访问 `/ui` 直接 `403`；
  - 升级 `ApprovalManager` 支持**控制台顶部审批卡片 ↔ 桌面置顶 Tk 审批窗双端抢答**，任意一端处理后另一端自动关闭。

### 测试与质量
- 新增 `tests/test_v04_continuity_and_console.py`，全量单元测试 **27 / 27 passed**。

---

## v0.3.1 (2026-12-04)

- 合并 PR #1（感谢 `@dayDReam-10`）：修正 `pyproject.toml` 中 `[project.urls]` 导致 `dependencies` 作用域错位的问题；
- 对齐 PEP 639 许可证声明（`setuptools>=77.0` + `license = "MIT"` + `license-files = ["LICENSE"]`），消除高版本 setuptools `InvalidConfigError`；
- 新增 `test_pyproject_packaging_metadata_valid` 打包元数据防回退单测。

---

## v0.3.0 (2026-12-03)

- 首个开源版本发布：100% 独立无上游依附 Windows MCP 桥接与安全守护完全体（OAuth 2.1 + PKCE、26 项内置工具、四档策略防火墙、会话目录热授权、出站密钥脱敏盾、Cloudflare Tunnel 直管、系统托盘与一键紧急熔断）。
