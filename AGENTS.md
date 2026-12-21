# AGENTS.md — 给 AI 协作者与人类开发者的约定

这个仓库是 **LAAP-dive**（Aris 的桌面悬浮球）。任何 agent 或人在动手前，先读这 40 行。

## 1. 事实基础（别猜）

- 端口：网关 WS **8814**，控制口 HTTP **8815**，静态页 **8812**（见 `launcher.py`）。
- 单文件模块：`app/laap_dive_*.py` 互相用顶层模块名 import（`import laap_dive_chatlog as CL`）。
  运行/单测时把 `app/` 放进 `sys.path` 即可，不要把它们当 package 改名。
- 状态目录默认 `_state/`（由 `LAAP_DIVE_STATE_DIR` / `LAAP_DIVE_SETTINGS` 覆盖）。
  **单测必须用 `tempfile.mkdtemp()` 隔离**，绝不能写到真 `_state`（里面有 lorry 的 key 与账本）。
- 前端在 `web/`（React + Vite），构建产物 `web/dist/`；`launcher.py` 用 `web/` 做静态根。

## 2. 硬规则

1. **密钥 / 状态不入库**：`_state/`、`*.log`、`web/dist`、`node_modules` 都在 `.gitignore` 里。不要用 `git add -f` 绕过。
2. **改前端必须 `npm run build` 且 `npm run typecheck` 过**，并在 PR 里写清看过的证据（截图 / 自检脚本输出）。
3. **改 Python 必须过** `python -m compileall -q app launcher.py` 和 `python scripts/dev_check.py`（= CI 的本地版）。
4. **不删契约**：`/config` `/status` `/tool` `/say` `/history/*` `/screen/*` `/proactive` `/media` 这些控制口路由、WS 事件与 `_state` 里的字段名是外部接口（面板、小智硬件、别的 agent 在用）。改字段 = 破坏性变更，先加别名。
5. **失败要说出来**：try/except 吞异常时至少记日志或返回值里带 `error`。不要 `except Exception: pass` 静默。
6. **连续值不进 React state**（电平 / 时间 / 指针 — 走 ref + CSS 变量 + rAF），见 `web/src/SkydiveChat.tsx` 顶部注释。
7. **不凭印象写路径**：动代码前先 `grep`/`read` 确认。文档与代码不一致时以代码为准并修文档。

## 3. 做什么之前

- 先看 `docs/` 里的设计文档（全双工语音方案 / 悬浮窗设计 / 日历与主动观察 / 安装包）。
- 先看 `git log --oneline -15`，别重复别人刚做的。
- 一个小任务一个 PR；PR 描述写：**改了什么 / 为什么 / 怎么验的**。

## 4. 本机开发流程

```bash
python scripts/dev_check.py          # = CI 本地版：compile + 全部单测（自动发现）(+ 前端若装了 node)
python scripts/dev_check.py --web    # 连前端 typecheck+build 一起
```

## 5. 目录速查

| 想改… | 改这个 |
| --- | --- |
| 语音全双工网关 | `app/laap_dive_gateway.py` |
| 打字脑 / function calling | `app/laap_dive_textbrain.py` |
| 工具定义（总表） | `app/laap_dive_tools.py` |
| 屏幕 token / 标注 | `app/laap_dive_screentok.py` |
| 主动观察 | `app/laap_dive_proactive.py` |
| 慢脑 / 工人 | `app/laap_dive_brain.py` / `app/laap_dive_worker.py` |
| 设置 / 默认值 | `app/laap_dive_settings.py` |
| 控制口 API | `app/laap_dive_control.py` |
| 悬浮球 / 聊天框 UI | `web/src/SkydiveChat.tsx` (+ `skydiveOrb.ts`, `diveAudio.ts`, `skydive-chat.css`) |
| 桌面球窗口 | `app/skydive_ball.py` |
| 打包 | `scripts/build_dist.py` |
