# LAAP-dive

**Aris 的桌面悬浮球**：点一下球就说话（全双工语音），也能打字；它看得见屏幕、能开 App / 查网页 / 跑工具，慢活丢给"慢脑"异步做，做完回来告诉你。

LAAP-dive 是 LAAP 数字生命体（Aris）在 Windows 桌面上的一个**身体**——一个常驻右下角的发光点云球，加一个动效聊天框。它不属于任何一个模型：语音上行到豆包实时语音（Seeduplex）全双工网关，文字/工具走同一张工具表，模型与 key 都在设置里换。

> 私有仓库 · MIT License（见 [LICENSE](LICENSE)）

## 它能做什么

| 能力 | 说明 |
| --- | --- |
| 全双工语音 | 麦克风 16k PCM 实时上送，网关回 24k PCM + 文字事件；AudioWorklet 采集/播放，离开主线程；可随时打断 |
| 打字对话 | 文字脑复用同一张工具表（function calling），带 LAAP MCP 工具面（`laap_tool_search` / `laap_tool_call`） |
| 屏幕感知 | `screen_tokens` 每拍把这一屏编译成几十到几百 token 的文本（dHash 指纹 + UIA 元素 + 按需多模态语义），`screen_annotate` 画九宫格 + 顶栏 |
| 主动观察 | 看着屏幕决定"这时候该不该说一句"：错误标题 / 久停 触发；同一屏不重复、每小时有上限、没人在场不发 |
| 工具 / 快脑 | 开 App（本地 exe 索引 + 开始菜单）、看屏幕、截图、联网搜索、生图、记忆、日程（日历按天翻对话账本） |
| 慢脑 | 长任务异步派给工人进程（`delegate_task`），任务账本落盘，幂等 + 超时 + 独立验收 |
| 日历 | 按天翻：语音 / 打字 / 主动 / 硬件设备 四源合成时间线（读取 `chat-log.jsonl` + 小智 dialog DB） |
| 设置页 | 所有开关都在设置里：语音引擎（自动/云端/本地）、主动观察、LAAP 开关、阈值、密钥 |
| 本地快捷动作 | 「音量小点」「下一个标签」「放大页面」「滚轮向下」「静音」…… 不调模型、不等桥，毫秒级直做（`app/laap_dive_actions.py`）；30 秒内「再来一点」复用上次动作 |
| 本地输入兜底 | 小智桥不在时，`click / type_text / press_keys` 落 `laap_dive_input.py`（ctypes SendInput），`screen_snapshot` 退化为屏幕 token；`highlight_text` 用 UIA 找元素 → 蓝框截图 |
| 探索研究模式 | 「深研」按钮 / `deep_research` 工具：立题 → 分节取证（web_search + 抓原文剪摘录）→ 分节写作（动态上下文：只载入本节相关证据 + 前文一句话要点）→ 审稿 → 定向修订 → 成稿（摘要/参考文献/方法与局限），万字级 md 落盘 `_state/dive-research/` |
| 无边框舞台 | 图 / 视频 / 录音直接摊在桌面上：`WindowStyle=None + AllowsTransparency + 圆角柔影`，拖哪走哪，双击 / 右键 / Esc 收起（`laap_dive_stage` + `skydive_stage_win`） |
| 多模态对话 | 气泡里能出图 / 视频 / 录音（`/say` 回 `media`，`clip:true` 把回复合成 wav）；也可把图/录音丢进对话框（`/media/upload`）；图点一下就上屏 |

## 架构

```
           ┌────────────────────────── 浏览器 / pywebview 悬浮球 ──────────────────────────┐
           │  web/src/SkydiveChat.tsx   点云球 (skydiveOrb.ts) + 聊天框 + 日历 + 设置       │
           │  web/src/diveAudio.ts      AudioWorklet: dive-capture / dive-player            │
           └───────────────┬──────────────────────────────┬──────────────────────────────────┘
                WS :8814    │                              │   HTTP :8815 (控制口)
                            ▼                              ▼
   laap_dive_gateway ── laap_dive_control ── laap_dive_settings ── laap_dive_chatlog
        │  ├── 云端全双工：豆包实时语音 Seeduplex (wss)
        │  └── 本地会话：能量 VAD → /asr → 文字脑 → /tts (laap_dive_localvoice)
        ├── laap_dive_textbrain   (打字脑 / function calling + 工具表)
        ├── laap_dive_tools       (工具总表：见下)
        ├── laap_dive_brain / laap_dive_worker   (慢脑 + 工人)
        ├── laap_dive_screentok / laap_dive_proactive  (屏幕 token / 主动观察)
        └── laap_dive_laap / laap_dive_nerve / laap_dive_prefs (LAAP 接入：MCP 工具面、神经底板、偏好)
```

- **`:8814`** 网关（WS 语音 + HTTP `/ping`）
- **`:8815`** 控制口（`/config` `/status` `/tool` `/say` `/history/*` `/screen/*` `/proactive` `/media` `/research` `/stage` `/media/upload` …）
- **`:8812`** 静态页（`web/dist`，`skydive-ball.html` / `skydive-chat-demo.html`）

> 本地鉴权（0.4.0 起）：控制口与网关的 WS 都要令牌 —— `<STATE>/dive-token.txt`（首次启动自动生成）。
> 前端由悬浮球窗口打开时 URL 上带 `?token=`，之后的 fetch 走 `X-Dive-Token`、WS 走 `?token=`。
> 手动调接口：`curl -H "X-Dive-Token: $(cat ~/.laap/dive/dive-token.txt)" http://127.0.0.1:8815/status`。
> `/ping`、`/health` 仍公开（launcher 探活用）。`LAAP_DIVE_NO_AUTH=1` 仅供排障。

## 快速开始（开发）

前置：Python 3.11+（建议用自带运行时或 venv），Node 20+（仅前端构建）。

```powershell
# 1) 前端构建（web/dist）
cd web
npm ci
npm run build

# 2) 起网关 + 控制口（最小：直接跑）
cd ..
python app/laap_dive_gateway.py      # WS :8814
python app/laap_dive_control.py      # HTTP :8815

# 3) 用打成包的方式一键起（需要本机有 python 运行时；见 scripts/build_dist.py）
python launcher.py start             # 网关 + 静态页 + 悬浮球窗口
python launcher.py status
python launcher.py stop
```

设置存 `_state/dive-settings.json`（可用 `LAAP_DIVE_SETTINGS` 指到别处；单测/CI 都用临时目录隔离）。

### 打包（自带 Python 的独立包）

```
python scripts/build_dist.py --out <目录> [--zip] [--python-src <自带 python 运行时目录>]
```

把 `app/` + `web/dist` + `launcher.py` + 自带 Python 运行时装成一个文件夹（`LAAP-dive.cmd` 双击即用）。

## 目录结构

```
app/                 Python 核心（网关 / 控制口 / 文字脑 / 工具表 / 屏幕 token / 主动观察 / 慢脑 / 设置 / 账本 …）
app/scripts/         PowerShell 动作工人 / UIA 找元素（来自 DeepDive，MIT）
web/                 前端源码（React + Vite）：SkydiveChat / skydiveOrb / diveAudio / css
launcher.py          独立包入口：start / stop / status（网关 + 静态页 + 悬浮球窗口）
scripts/build_dist.py  打独立包
tests/               单测（proactive 规则、五角色路由 + 安全门）
docs/                设计文档（全双工语音方案 / 悬浮窗设计 / 安装包 / 日历与主动观察 …）
.github/workflows/   CI（持续开发系统）
AGENTS.md            给 AI / 协作者的开发约定
```

## 测试

```bash
# 单元测试（不需要网络/模型；用临时 state 隔离）
python tests/test_proactive_unit.py
python tests/selftest_roles_guard.py   # 依赖本机环境（ollama 等）时会自适应

# 语法检查（CI 也跑）
python -m compileall -q app launcher.py
```

## 持续开发

- CI：`.github/workflows/ci.yml`（每次 push / PR：Python 语法 + 单测 + 前端 typecheck/build）
- 流程与约定：`AGENTS.md`、`CONTRIBUTING.md`
- 议题 / PR 模板：`.github/ISSUE_TEMPLATE/`、`.github/pull_request_template.md`

## 致谢 / 第三方

- [Freefall](https://github.com/walidboulanouar/freefall)（MIT）—— 语音+屏幕 agent 的交互模型、dry-run、Esc×2 停止等设计参考
- [DeepDive](https://github.com/DocWorkBox/DeepDive)（MIT）—— 本地 SenseVoice 转写、OCR/UIA 定位、屏幕标注、本地快捷动作（见 `docs/`）
- [DeskDive](https://github.com/) / pipecat / mem0 —— 架构参考（见 docs）
