# LAAP 专属 Skydive：全双工语音凭据清单 + 接入方案

2026-12-20 · 依据：Seeduplex、Seed-Realtime 两份官方文档（页面更新 2026-12-17）、TTS 3.0 WS 文档、API Key 使用文档；仓库代码在 D:\LAAP\laap-hardware。**未发任何联网请求。**

## 1. 两份文档是什么

| | 端到端实时语音（Seeduplex） | 端到端实时音视频通话（Seed-Realtime / Doubao-Seed-Realtime-1.0） |
|---|---|---|
| 定位 | 豆包实时语音模型 3.0：全双工、端到端语音对话，ASR+对话+TTS 一体，支持插话打断 | Seeduplex 3.0 基础上加画面：视频帧/图片 ≤2 FPS + 火山搜图 |
| 端点 | `wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue` | `wss://openspeech.bytedance.com/api/v3/realtime` |
| 协议 | WebSocket + Realtime 事件协议（JSON 文本帧：`session.create` / `input_audio_buffer.append` / `response.cancel` / `session.close`…） | 同一套事件；多 `input_image_buffer.append`，状态机改由服务端 `response.created`→`canceled/done` 驱动（客户端只维护 LISTENING/SPEAKING，ASR 仅作字幕） |
| 鉴权 | 仅请求头 `X-Api-Key`（旧版控制台 appid+token 仍兼容，文档称将下线） | 同左 |
| 会话参数 | `session.model="1.2.6.1"`；`instructions` 系统提示词；`audio.output.voice` 支持 TTS2.0/3.0 音色与复刻音色 | `session.model="1.3.0.0"`；`extension.video`；`extension.dialog.visual_search_config.search_api_key` |
| 音频 | 入 16kHz `pcm`（20ms/包=640B，须按实时节奏发）或 `speech_opus`；出 24kHz `pcm` / `pcm_s16le` / `ogg_opus` | 同左 |
| 接自己的逻辑 | `tools` 做 Function Calling：`response.function_call_arguments.done` → `conversation.item.create(role=tool, call_id)`；`speech_text_buffer.replacement.append/commit` 可直接指定朗读文本 | 同左 + 画面 |

**结论**：悬浮语音球走 **Seeduplex**；Seed-Realtime 是「带眼睛」的版本（多图搜 Key），留到看屏幕阶段，纯语音不用。

## 2. 凭据清单

- 文档共同要求只有 **`X-Api-Key`** 一个请求头；官方《API Key使用》写明「填入 header 即可，不用填写 appid」。
- **不需要**：App ID、Access Token、Resource ID、Bot ID、`{voice_id}` 路径参数（duplex 的音色写在 `session.audio.output.voice`）。

| 项 | 现状 | 说明 |
|---|---|---|
| API Key | 已有：`04b9e7bc-ccb3-4441-a58a-59dfc7758a07` | 已验证通 TTS 3.0 WS；对 Seeduplex 是否开通/授权**未验证**（按文档同一控制台同一把 key 即可） |
| Seeduplex 服务开通 | 未知，大概率缺 | 控制台需开通「端到端实时语音」，并确认并发/QPS 配额 |
| 输出音色授权 | 待确认 | 计划用 `multi_female_xiaohe_taiwan_v3_uranus_bigtts`（小何 3.0）；文档写支持 TTS2.0/3.0 音色列表，但另有 S2S 全双工音色列表（tone-list-3），以控制台为准 |
| 可选：ASR 热词/替换词表 | 缺，不阻塞 | `extension.asr.extra.boosting_table_id` 等，自学习平台里建 |
| 可选：图搜 API Key | 缺，不需要 | 仅 Seed-Realtime 的 `visual_search_config` 用 |

**需要 lorry 在火山控制台给的东西**：
1. 开通【端到端实时语音（Seeduplex）】服务，回报是否开通 + 并发/QPS 额度。
2. 到「控制台 > API Key 管理」（console.volcengine.com/speech/new/setting/apikeys）确认现有 key 对该服务可用；若 key 按服务授权，新建一把发我（只进本机环境变量 `LAAP_SKYDIVE_VOLC_API_KEY`，不进前端、不进仓库）。
3. 确认小何 3.0（`multi_female_xiaohe_taiwan_v3_uranus_bigtts`）在 S2S 双工可出声；不行就从控制台 S2S 音色列表挑一个可用 ID 回我。
4. （可选）热词表 id；不阻塞原型。

## 3. 接法：全双工语音 → LAAP agent → 语音回去

仓库端口（以代码为准，没有 9081）：面板 HTTP **8805**（`laap-hardware/laap_panel.py`，`LAAP_PANEL_PORT`；前端 `panel-ui/src/config.ts` 同源 `/api`）；独立语音 WS **8810**（`laap_voice_server.py`，给小智设备用）。
- Agent 入口：`POST /api/agent/chat`（`laap_panel_agent.py`，SSE：`stream_chunk` / `tool_call` / `tool_result` / `skill_loaded` / `turn_end` / `error`；默认引擎 `laap_agent_pro`，可退 `laap_agent_loop`）。
- 语音端点：`/api/voice/status`、`/api/voice/session`、`/api/voice/asr`、`/api/voice/tts`（`laap_panel.py`）。`laap_volcano_tts_v3_protocol.py` 是旧二进制 `/api/v3/tts/bidirection`（seed-tts-2.0），与 3.0 JSON WS、duplex 都不是一套；`laap_voice_tts.py` 的 volcano 合成仍是占位（45000030）。

Seeduplex 是端到端模型（自带 ASR+对话+TTS），LLM 换不了，但有两条路：

**A. Seeduplex 跑全双工，LAAP agent 当工具（推荐先做）**

```
麦克风 16k pcm/20ms ─WS─▶ 本机 Skydive 网关(新, 暂定 :8812) ─WSS+X-Api-Key─▶ openspeech…/api/v3/duplex/realtime/dialogue
    浏览器悬浮球 ◀─(面板同源反代 /api/skydive/ws)─ 网关（key 只留服务端）
    FC：response.function_call_arguments.done → 网关 POST http://127.0.0.1:8805/api/agent/chat {text, sessionId}
        → 读 SSE 到 turn_end → conversation.item.create(role=tool, call_id=同值, text=最终答复) → 模型继续生成语音
```

- `session.create`：`model=1.2.6.1`、`instructions`=Aris 人设摘要、`audio.output.voice`=小何3.0、`tools=[laap_agent(task)]`。
- 四态映射（Seeduplex）：`transcription.delta/completed` →「听」；FC 触发、SSE 在跑 →「想」；出现 `tool_call`/`tool_result` →「做」；`response.output_audio.*` 播放中 →「说」。（1.3.0.0 以 `response.*` 为准）
- 打断：客户端发 `response.cancel`，收到 `response.canceled` ack 即丢播放缓冲；Seed-Realtime 1.3.0.0 用户开口时服务端主动下发 `response.canceled`，收到就清缓冲。麦克风关要发 `input_audio_mute.commit`、恢复发 `input_audio_unmute.commit`（否则上行保活超时）。
- 兜底：FC 不稳时用 `speech_text_buffer.replacement.append/commit`，把 agent 的回复文本直接交给 duplex 朗读（模型不闲聊，只当 TTS）。

**B. 自拼管道（brain 完全自己控）**：流式 ASR → `/api/agent/chat` → TTS 3.0 WS（`wss://voice.cn-beijing.volces.com/api/v3/text-to-speech/{voice_id}/streaming-input`，`X-Api-Key`，已验证）。不用开通 Seeduplex，但 VAD/打断/首音要自己做；作 A 的降级和对照。

## 4. 最小原型（本轮已交付）

- `laap-hardware/panel-ui/src/SkydiveOverlay.tsx`（+ `skydive-overlay.css`）：悬浮语音球。状态沿用 `useVoice.ts` 的 `VoiceState`：off 待机 / listening 听 / thinking 想 / speaking 说 / working 做；传了 `stream` 就用 Web Audio `AnalyserNode`（`getByteTimeDomainData` 求 RMS）驱动流动感知条，没流/没麦用按状态塑形的模拟电平（也可用 `level` 注入）。`data-state` / `data-source` 供断言。
- demo：`panel-ui/fixtures/skydive-preview.html` + `skydive-preview.tsx`（四态并排 + 右下悬浮示例 + 「用真麦克风」按钮切 AnalyserNode）。
- 截图脚本：`laap-hardware/tests/verify_skydive_overlay_ui.py`（Vite dev + Playwright chromium，失败回退 `channel="msedge"`）→ 截图在 `laap-hardware/_shots/skydive/`。

## 5. 未验与风险

- 未联网调火山：key 对 Seeduplex 的权限、小何 3.0 能否作 duplex 输出、真实首音/打断延迟，都要等 lorry 开通后做一次网关冒烟（发 `session.create` 就能判鉴权）。
- 原型只到 UI 层，未接真后端；未改 `laap_code_workspace.py` / `laap_agent_pro.py`；未动 `Fernly.tsx` 主界面。
- 浏览器没有真正 AEC：外放可能把 Aris 的声音当用户说话；默认 `echoCancellation:true`，建议耳机。
- 网关尚未编写（本轮范围外）；WebSocket 库 `websockets 15.0.1` 已在本机 Python 可用。
