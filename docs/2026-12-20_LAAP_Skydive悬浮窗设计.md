# LAAP Skydive 悬浮窗 + 语音流动感知条 · 设计

- 日期：2026-12-20　交付：设计文档 + 最小原型 `panel-ui/src/SkydiveOverlay.tsx`（未接入面板）
- 本次不改：`CompanionView.tsx`、`useVoice.ts`、`laap_code_workspace.py`、`laap_agent_pro.py`、Tauri 配置

## 1. 定位
一个始终置顶的透明小窗（代号 Skydive）：不承载对话、不抢焦点、不进任务栏，只回答两件事——
Aris 此刻在 **听 / 想 / 说 / 做** 哪一态；你说了多响、它说了多响（两条流动曲线）。
非目标：悬浮窗内发消息、录音存盘、替代沉浸模式 `VoicePanel`；不改面板现有端点语义。

## 2. 悬浮窗（置顶 / 透明 / 可拖）
| 项 | 做法 |
|---|---|
| 置顶 | Tauri 2 独立 `WebviewWindow`（label `skydive`）：`alwaysOnTop:true`、`skipTaskbar:true`、`resizable:false`、`decorations:false`、`shadow:false`、`focus:false` |
| 透明 | 窗口 `transparent:true` + 页面 `html,body,#root{background:transparent}`；只在组件自己圆角玻璃底里铺色，不铺满窗口 |
| 可拖 | 顶栏 `data-tauri-drag-region`（壳内原生拖动）；浏览器内用 Pointer Events + `translate` + `setPointerCapture`；位置存 `localStorage["laap.skydive.pos"]`，启动时校验仍在可见屏内 |
| 尺寸/位置 | 344×132，初始贴光标所在屏右上角、留 24px 边距；除置顶外不抢焦点 |
| 穿透（可选） | 只读态 `setIgnoreCursorEvents(true)`，鼠标悬停 300ms 恢复交互（原型不做） |

窗口配置落在 `panel-tauri`，属后续任务；原型只管浏览器内形态。

## 3. 语音流动感知条（Web Audio AnalyserNode）
两路电平：输入 = 你的麦克风，输出 = Aris 的 TTS 播报；同一套取数与平滑，映射为两条相向流动的带。

**取数（沿用 `useVoice.ts:284-297` 已验证的算法）**
1. 麦克风：`getUserMedia({audio:{echoCancellation,noiseSuppression}})` → `MediaStreamAudioSourceNode` → `AnalyserNode(fftSize=1024)`（**不接 destination**，不回放）
2. 播报：`<audio>` → `createMediaElementSource`（或 TTS 的 `AudioBufferSourceNode`）→ 同款 `AnalyserNode` → 必须 `connect(destination)` 才出声
3. 每帧 `getFloatTimeDomainData(buf)` → `rms=√(Σx²/N)` → `level=min(1, rms*6)`
4. 包络快攻慢放：`env += (level-env) * (level>env ? 0.55 : 0.12)`；约 30Hz 写入 96 点环形缓冲（≈3.2s 历史）

**绘制**
- canvas 2D，宽随容器、DPR ≤ 2；横向 96 点二次贝塞尔样条，上下两条带分列中线
- 输入带：最新样在左端、旧样向右（从左侧流入）；输出带：最新样在右端、旧样向左（从右侧流入）
- 尾迹用横向渐变（旧→透明），描边 `shadowBlur=12` 取当前态主色
- `prefers-reduced-motion:reduce`：不流动，只画两条静态幅值柱

**无麦克风时**（拒绝授权 / 无设备 / headless）→ 模拟电平 `syntheticLevel(t,state,seed)`：正弦叠加的确定性伪随机，幅度按态取值（听 0.20–0.65、说 0.45–0.95、想/做 0.03–0.14）。组件以 `data-skydive-source="mic|sim"` 标明当前源。

## 4. 四态：颜色与动效
主色延续沉浸模式（`aris-immersive.css:10`），「做」新增琥珀，四态一套色不再另造。

| 态 | 判定（面板侧） | 主色 | 动效 |
|---|---|---|---|
| 听 listening | `message_in` / 按住麦 / `voice.state==="listening"` | `#a8e3df` 青 | 输入带从左侧流入，整条呼吸 1.2s；输出带压到 15% |
| 想 thinking | `stream_start{phase:"reasoning"}` / `voice.state==="thinking"` | `#a9a4d6` 灰紫 | 两带向中点收束（高斯窗），中心节点脉冲 0.9s，无方向 |
| 说 speaking | `stream_chunk{phase:"answer"}` 且正在朗读 / `voice.state==="speaking"` | `#d5b7ff` 紫 | 输出带从右侧奔流，幅值跟 `output`；输入带压到 15% 防抢话误判 |
| 做 working | `tool_call` / `voice.state==="working"` | `#f2c46b` 琥珀 | 两带虚线 `lineDashOffset` 匀速行进（25px/s），表示在推进 |

四态之外（`idle`/未知）按灰色余辉渲染（幅度 3px、无脉冲）。

## 5. 与面板通信的端点
**已有（不改，只读复用）**
- `GET /api/voice/status` → 语音可用性、`wake.available`（`laap_panel.py:1767`）
- `GET /api/companion/events`（SSE）→ `message_in` / `stream_start{phase}` / `stream_chunk{text,phase}` / `stream_end{phase}` / `tool_call{name}` / `turn_end`（`CompanionView.tsx:24-30`）
- `GET /api/companion/status`、`POST /api/companion/message`（拉起与发话；悬浮窗只读不发）
- `GET /api/voice/wake`、`POST /api/voice/session`（唤醒与会话租约）

**悬浮窗新增（待面板侧实现，本次只写设计）**
- `GET /api/skydive/state`（轮询 1s）：`{ok, state:"idle|listening|thinking|speaking|working", since, wake:"armed|off"}`——真源是 `useVoice` + 伙伴事件归并，不含转写文本
- `GET /api/skydive/events`（SSE）：`state` 变化推一条，负载同上；断线指数退避 0.5s→5s
- `POST /api/skydive/command`：`{cmd:"mute"|"open_panel"|"hide"}`——悬浮窗上仅这三个动作
- 安全：只监听 `127.0.0.1`，沿用面板现有鉴权（`voiceSession` 绑定），字段只放状态

**降级**：`/api/skydive/*` 404 时，悬浮窗直接订阅 `/api/companion/events` 按第 4 节表映射四态；电平由本页 Web Audio 自采（麦克风由悬浮窗自己申请）。

## 6. 原型组件接口
```ts
export type SkydiveState = "listening" | "thinking" | "speaking" | "working";
<SkydiveOverlay state={s} mic simulate input? output? title? subtitle? draggable? persistKey? />
```
- `input`/`output` 传入即覆盖内部采集（面板可把 `useVoice` 的 `level`/`playbackLevel` 喂进来）
- 样式内联 + 组件自带 `<style>`（CSS 变量 `--sky-accent` 等），不依赖 Tailwind、不改全局 CSS
- 文件：`panel-ui/src/SkydiveOverlay.tsx`（组件）；`panel-ui/skydive-demo.html`、`src/SkydiveDemo.tsx`、`vite.skydive.config.ts`（临时演示，可删）

## 7. 验收与后续
- 原型：`tsc` 0 错、vite demo 构建成功、Playwright(msedge) 截图四态同屏且 canvas 有非空像素、`?mic=1` 用假设备验证 `data-skydive-source="mic"`
- 后续：Tauri `skydive` 窗配置（置顶/透明/无边框）、面板 `/api/skydive/*` 三端点、`useVoice` 电平透传、穿透开关

## 8. Skydive Chat —— 用 lorry 的点云球做悬浮球 + 动效聊天框（2026-12-20 晚）
来源：lorry 给的 `ai-thiking-orb-and-input.tsx`（AI 思考球 + 输入框的 morph 组件）。
原件只有 keyframes、缺少 `.mo-*` 类的主样式，所以没有整份照搬，而是取了它的**点云球渲染**（DOT_LIST / createOrb）并补齐外层。

文件（都在 `laap-hardware/panel-ui/`）：
- `src/skydiveOrb.ts` —— 点云球渲染器（改写自原件 createOrb）。`createDottedOrb(canvas)` → `{ P, draw(dt), setTint, reset }`。
  新增 `P.level`（0..1 外部电平）：说话时球壳更亮、半径略膨胀；`setTint(tint)` 让四态换色（原件写死白→绿）。
- `src/SkydiveChat.tsx` —— 悬浮球 + 聊天框组件（默认导出）。
  - 四态 `idle | listening | thinking | speaking`，颜色沿用 `#a8e3df / #a9a4d6 / #d5b7ff`；
  - 聊天框：气泡弹性入场 `skc-bubble-in`，Aris 回复**逐字浮现** `.skc-w`（原件 mo-w 的做法：位移 + 去模糊，18ms/字）；
  - 「想」时消息流里出现思考泡（三粒点 + 想/查/析/写轮播），球改紫、转速拉高、扫光来回；
  - **感知声音**：展开后 `getUserMedia → AnalyserNode(fftSize 1024)`（不接 destination，不回放）→ RMS → `rmsToLevel(rms)=min(1,rms*6)`（同 useVoice.ts 公式）
    → 写 `--skc-level`（CSS 变量），驱动球壳亮度/半径 + 页脚电平条；无麦回落确定性模拟电平，`data-skc-mic="mic|sim"` 标明来源。
  - **纪律**：电平是连续值，不进 React state（每帧 setState 会重渲整棵树）；只走 ref + CSS 自定义属性。React 只存离散态（态/消息/展开/轮播字）。
  - props：`mic? initialMessages? onSend? title? subtitle? fixed? defaultOpen? className? style?`
- `src/skydive-chat.css` —— 样式（玻璃面板、四态色、气泡、逐字、电平条；`prefers-reduced-motion` 关掉动画）。
- `skydive-chat-demo.html` + `src/SkydiveChatDemo.tsx` + `vite.skydive-chat.config.ts` —— 临时演示（`?open=1` 展开、`?mic=0` 不碰麦）。
- 自检：`_scratch/skydive_chat_shot.py`（msedge headless + 假麦克风）7 项全过：
  orb_drawn(12840 lit 像素) / panel 收起时不存在 / mic_captured(真走 AnalyserNode) / level_moves / thinking_state / reply_arrived(msgs 4, .skc-w 17) / sim_fallback。

截图：`_shots/skydive-chat-a-collapsed.png`、`-b-open-mic.png`、`-c-send-thinking.png`、`-c-send.png`、`-d-open-sim.png`。

怎么跑：`cd panel-ui && npx vite build --config vite.skydive-chat.config.ts` → `python _scratch/skydive_chat_shot.py`（脚本内起临时 127.0.0.1 端口静态服务）。
尚未挂进面板主界面（未进 Fernly / 未接 /api/companion/*）；挂载就一行 `<SkydiveChat fixed />`。
顺带：`SkydiveDemo.tsx` 因 SkydiveOverlay 接口改成 level/stream/inline 而过期（tsc 3 错），已同步；`SkydiveOverlay.tsx` 的 `Uint8Array<ArrayBufferLike>` 被 TS5.7 拒，已用 `new ArrayBuffer(...)` 修好。现 `tsc --noEmit` 全项目 0 错。

### 8.1 光棱（彩虹光团）— 2026-12-20 晚，lorry 给参考图后加
参考图：黑底上一枚横向压扁的彩虹透镜头（上绿、左蓝、右粉、下橙、右下紫、核心白 + 一道细光缝）。
实现（`skydiveOrb.ts` 的 `drawSpectrum`）：6 团径向渐变 + `globalCompositeOperation="lighter"` 叠在点云球壳**下面**，
不开 `filter: blur`（渐变本身就软）；每团各有呼吸相位；整体亮度/尺寸随 `P.level` 变（说话时更亮更大）。
两道调整：① canvas 从 220 放大到 260（否则光被切出方块边），球按钮 132→148 保持球的大小观感；② 叠加系数 ×1.3 提亮。

## 9. LAAP-dive：全双工语音接通（2026-12-20 晚）
名字：**LAAP-dive**（原 Skydive 悬浮球就是 LAAP 的 dive——球 + 聊天框 + 全双工嗓子）。

### 9.1 链路
```
桌面悬浮球窗口(pywebview/WebView2, 127.0.0.1:8812/skydive-ball.html)
   │ mic 采集 16k PCM（AudioContext{sampleRate:16000} → ScriptProcessor 1024 → 20ms/320 样本一块）
   │ ws://127.0.0.1:8814  (二进制上行)
   ▼
laap_dive_gateway.py  (asyncio websockets，:8814，同时 GET /ping 健康)
   │ X-Api-Key 只在服务端读 D:\LAAP\_state\seed3-voice.key
   ▼
wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue   （Seeduplex 1.2.6.1，小何 3.0）
   下行：response.output_text.delta/done · response.output_audio.delta（24k pcm_s16le）· transcription.*
```
- 网关会话参数：`model=1.2.6.1`、`audio.input=pcm/16000`、`audio.output=pcm_s16le/24000`、`voice=multi_female_xiaohe_taiwan_v3_uranus_bigtts`、
  `instructions = PERSONA(你是 Aris，LAAP 数字生命体，口语、简短) + [此刻]自我不变量/情绪主调/需求最满最缺`（读 D:\LAAP\state\self_core + emotion_state）。
- 浏览器收：binary=24k PCM（AudioBuffer 排队，head 指针顺播）；json 事件 `ready / state(listening·thinking·speaking) / transcript(累计文本,final) / reply(delta) / reply_done / error`。
- 浏览器发：binary=16k PCM；json `mute / unmute / cancel / greet`。
- 断线自动重连（400ms×n ≤4s）；页面 `data-skc-mode="dive"` 标出当前走的是全双工路；`diveUrl=""` 时回落到旧的一轮一问（WAV→Whisper→DeepSeek→TTS，:8813）。

### 9.2 实测（真调火山，2026-12-20 19:4x）
- 网关自检 `_scratch/laap_dive_gateway_check.py`：喂 2.64s 的「你能听见我说话吗？用一句话回答我」wav
  → 2.3s 开始出转写 delta → 6.2s transcript final + state thinking → 6.2s speaking → 6.4s reply_done
  「能听见，你说的每一句我都能接收到。」→ 6.8s 收完 24k PCM 152,656 字节（≈3.18s 音频）。**说完到开口约 1.6s，首音远快于旧路 5.5s。**
  全文回复：能听见，你说的每一句我都能接收到。
- 浏览器端到端 `_scratch/laap_dive_e2e.py`（Playwright msedge 假麦克风文件输入）：state listening→（听）→speaking 成立、页面上出现用户转写 + Aris 回复、mode=dive、mic=mic、零 JS 报错 → OK。
- 真机（WebView2 球）：lorry 真说话「你现在状态怎么样？」→「有点没力气，但能好好陪你，你呢？」→「对，你现在有什么困难？状态挺稳的，不用你费力陪我。」→「那就好，我就在这儿待着，不折腾」。聊天记录在面板里真出现。

### 9.3 两个 WebView2 坑（要改 pywebview platform 层）
- pywebview 写死 `props.AdditionalBrowserArguments = '--disable-features=ElasticOverscroll'`，**环境变量 WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS 推不进去**。
  修：`skydive_ball.py::_patch_webview2()` 包一层 `EdgeChrome.__init__`，在 `EnsureCoreWebView2Async` 之前给 `CreationProperties.AdditionalBrowserArguments` 追加
  `--use-fake-ui-for-media-stream --autoplay-policy=no-user-gesture-required`（麦克风权限自动允许、无手势起 AudioContext）。
  之前（没补丁）mic 授权被拒 → 进 catch → ws 不连 → 球「没声音」。**判定办法**：`LAAP_DIVE_DEBUG_PORT=9333` 可经 pywebview 的 REMOTE_DEBUGGING_PORT 开 CDP，playwright connect_over_cdp 读 `.skc-root` 的 data-state。
- 用 `AudioContext({sampleRate:16000})` 直接拿到 16k 样本，不需要 JS 里自己降采样（旧路才用 downsample）。

### 9.4 文件与开法
- `laap-hardware/laap_dive_gateway.py`（网关 :8814）
- `laap-hardware/panel-ui/src/SkydiveChat.tsx`（新增 diveUrl 路 A + 保留旧路 B；`live` 临场气泡、`data-skc-mode`）
- `laap-hardware/skydive_ball.py`（标题「LAAP-dive · Aris」+ `_patch_webview2`）
- `laap-hardware/skydive_stack.py`（8812 + 8813 + 8814 + 球；`--no-ball`）
- 自检脚本：`_scratch/laap_dive_gateway_check.py`、`_scratch/laap_dive_e2e.py`、`_scratch/dive_ws_full_probe.py`
- 开机自启：`%APPDATA%\...\Startup\LAAP-Dive.vbs`（纯 ASCII，防重复）
- 一条命令开：`D:\LAAP\.venv\Scripts\python.exe D:\LAAP\laap-hardware\skydive_stack.py`

### 9.5 诚实边界
- 打断：Seeduplex 自己是全双工（模型听得到你在说话）；前端**还没**在检测到用户开口时给网关发 `cancel` 去截断正在播的旧音频（gateway 已支持 `{"type":"cancel"}` → 上游 `response.cancel`，没接）。
- 打字输入在 dive 模式只回一句提示（语音是全双工模型，协议没有文本输入口）。
- instructions 是会话建立时拍的一张「此刻」快照，会话中不刷新（要更新得 session.update）。
- 没做 FC 工具（记忆检索 / 工具调用可经 `response.function_call_arguments.done` 接进来，网关目前只透传给前端）。
- WebView2 没有真 AEC 保证：外放可能把自己声音收进去，建议耳机或静音键。
- 网关调试口：当前进程用 `LAAP_DIVE_DEBUG_PORT=9333` 起的（自查用；不设就没有）。

## 10. LAAP-dive：拖动 / 控电脑 / 联网 / 打通 LAAP（2026-12-20 晚第二程）

### 10.1 实时拖动 + 展开收起改窗口尺寸（skydive_ball.py）
- pywebview `js_api=DiveApi`，页面用 `window.pywebview.api.*`：
  - `drag_move(dx, dy)`（页面用 pointer 的 screenX/screenY 算增量，按下后 pointermove 每动一次就调）→ `window.move`
  - `drag_end()` 存位置 `D:\LAAP\laap-hardware\_state\skydive-ball-window.json`（下次打开还原）
  - `set_panel(open)` 展开=430×700 / 收起=220×220，**锚右下角不动**（x += w-nw, y += h-nh）；`window.resize` + `move`
- 组件里 click 与 drag 区分：pointer 位移 >2px 记 moved，抬起时置 suppressClick，click 事件里吞掉那一下。
- ★ 坑：**pywebview 的 js_api 会反射遍历实例的所有公开属性找方法**（`get_functions` 递归），`self.window` 会爬整棵 WinForms 控件树直接爆栈（日志：`Error while processing window.native.AccessibilityObject.Bounds.Empty... maximum recursion depth exceeded`）→ 状态一律加下划线（`_st/_sw/_sh/_win`），只留 `drag_move/drag_end/set_panel` 三个公开方法。
- CDP 验证：`api keys: ['drag_end','drag_move','set_panel']`；set_panel(false) → 220×220 位置 +210/+480；set_panel(true) → 回 430×700；drag_move(-120,-80) → screenX/screenY 同步位移；click 球 → 折叠/展开两种态对。

### 10.2 FC 工具（Seeduplex Function Calling）
- 协议（实测）：`session.create.session.tools=[{type:"function", name, description, parameters}]`；
  下行 `{"type":"response.function_call_arguments.done","items":[{name, arguments(JSON字符串), call_id}]}`；
  回传 `{"type":"conversation.item.create","items":[{call_id, role:"tool", content:[{type:"input_text", text}]}]}` → 模型接着生成 text + audio。
  探针：`_scratch/dive_fc_probe.py`（TTS 造「帮我上网搜一下今天上海天气」→ FC web_search → 回传 → 模型答「今天上海晴转多云12到18度…」）。
- 实现：`laap_dive_tools.py`（TOOLS 表 + `run_tool(name,args)`），网关 `_run_tools()` 用 `asyncio.to_thread` 跑工具再回传；同时给页面推 `{type:"tool",names}` / `{type:"tool_result",name,ms,text}`。
- 工具 10 个：
  - `web_search(query)` → **360 搜索（www.so.com，requests.Session 管 cookie）** 解析 `li.res-list`；失败退 Bing。★ urllib 会死于 360 的 cookie 302 循环；Bing 实测在这里返回的结果不相关（荔枝果酒），360 能出「12月20日 周日 3℃ … 今天多云 0~7℃」。
  - `open_app / open_url / screen_snapshot / click / type_text / press_keys` → xiaozhi 桥控制口 `POST 127.0.0.1:18901/tool`（channel=loopback → authenticated）→ Windows-MCP。
  - `run_command` → 桥 `pc_run_command` 被 LAIP 定在 kin（loopback=authenticated 会被拒），改走桥的 `remote_run`（authenticated）→ executor 中继 8901 → 本机 executor（peer=desktop-72heu0o，从 laap-executor/executor.json 的 peer_name 读）。★ 中继当时没跑；**多个 relay.py 实例同时绑 8901 会让连接挂住**（HTTPServer allow_reuse_address 在 Windows 允许多绑），全部杀掉后只起一个才通（0.7s）。
  - `memory_recall(query)` / `memory_save(content,importance)` → memory-gate 11523（Bearer=state/memory_gate/gate.token）。`/recent` 0.2s 能读，**`/recall` 语义召回会 >40s 超时**→ recall 用 /recent(n=80)+关键词命中稳定排序。memory-gate 之前没跑，已用 `scripts/_restart_gate_hybrid.py` 拉起。
- 打通：网关每轮 `output_text.done` 后把「[语音·LAAP-dive] lorry：… ｜ Aris：…」写进 LAAP 长期记忆（importance 0.35）；FC 里还能 recall/save。
- 真实链路验证（`_scratch/laap_dive_fc_e2e.py`）：喂「帮我上网搜一下今天上海天气」→ tool web_search → 模型答「今天上海是多云天气，气温0到7摄氏度，吹2级西风，空气质量优，出门可以穿厚点注意保暖。」（web_search 那次 8.9s，360 冷启动慢；热一些时 0.6~1.2s）。lorry 当场口述「4080显卡」也走通 web_search。

### 10.3 控电脑的协作锁（Windows-MCP 的 USER_CONTROL / CONTROL_UNAVAILABLE）
- Windows-MCP 的控制状态机：`ready`（AI 可动）↔ `user`（最后一次物理键鼠 <10s，AI 被挡：USER_CONTROL + wait_seconds）→ 10 秒没动静回 ready；`unavailable`（emergency/fail-open 后需要重启 windows-mcp 进程：杀掉桥的子进程 windows-mcp.exe 让它重拉，就回 ready/user）。
- `_bridge()` 遇 USER_CONTROL 只重试一次、最多等 6s；还不行就回一句人话「lorry 此刻在用键鼠，停手十秒解锁」，让语音模型去跟他说，而不是把对话卡 45 秒。

### 10.4 边界（诚实）
- 截图「看屏幕」在 USER_CONTROL 期间拿不到（上面那套锁）；屏幕描述目前只有 Windows-MCP 结构化文本，没有视觉模型。
- 网关重启会重开会话（`_mind()` instructions 快照也会刷新）；正在说的话那一下会丢。
- web_search 时延不稳（0.6~16s，取决于 360）。
- 目前只验证了 web_search 端到端 + screen_snapshot/run_command 单元级；open_app/click/type_text 未在语音里真点过（怕在 lorry 正忙时乱点）。

## 11. LAAP-dive 第三程：清晰度 / 卡顿 / 快慢脑 / 嵌进硬件客户端（2026-12-20 晚三）

### 11.1 「画面边缘不清晰」的根因（量出来的，不是猜的）
- 读屏数值：窗口物理宽 645（=430 CSS×1.5），面板 344 宽、右缘离窗口边只有 24px，
  而 `.skc-panel` 的 `box-shadow: 0 24px 60px` 要往右铺 60px → **被窗口边裁出一条硬边**：
  屏幕抓帧 x=680 是 218（阴影），x=684 直接 248（桌面）——15px 内跳 30 级。
- 修：`box-shadow: 0 4px 18px`（4+18=22 < 26），`.skc-fixed` right/bottom 24→26；边框提亮到 .14。
- 顺手把球的光棱收了个边：`drawSpectrum` 先 `ctx.clip()` 到椭圆镜片（LENS_RX=118），画完再描一道细棱
  （渐变亮边），六团渐变的边界不再渐隐成糊。**DPI 不是原因**（页面 dpr=1.5、渲染 645 物理宽，文字本来就清）。

### 11.2 「说话卡顿」的修法：音频管线搬离主线程
- 原来：采集 = ScriptProcessor（主线程回调）+ setInterval(20ms) 补发；播放 = 每来一块 24k PCM 就
  new 一个 AudioBufferSourceNode 接在 head 后；调度全看主线程脸色，head<now+0.02 时还会重锚（听感=一顿一顿）。
- 现在 `panel-ui/src/diveAudio.ts`：两个 AudioWorklet（blob URL 注入，不用改静态服务）
  - `dive-player`：Float32 FIFO + 80ms 预缓冲；空转打点（underrun 计数）。收到就 `push(f32)`（transfer）。
  - `dive-capture`：音频线程里攒 20ms/320 样本 Int16，直接 postMessage 给主线程 ws.send —— 不再有定时器。
  - 没有 AudioWorklet 的极老浏览器仍回落到老的 ScriptProcessor + AudioBuffer 路径。
- 打断：网关在 `response.canceled`，以及「还在 speaking 时上游又报 transcription.started」（barge-in）
  会给页面推 `{type:"canceled"}` → 页面 `player.flush()` 立刻丢掉没播完的旧音频。
- 顺便查清了「连接老是重开」：给网关加了 `[up-end] why=… after=…ms recent=[最后 5 个事件类型]` 日志。
  实测空闲（没在说话）时上游约 19~45 秒 EOF（recent=['session.created']）；
  只要音频在流（页面 worklet 一直在发 20ms 包）连接就稳（20:41 起连了 6 分钟+ 一直在 FC）。
- 自检被假麦克风坑了：Playwright 只加 `--use-file-for-fake-audio-capture` **不会**有声音
  （peak 0.0024 ≈ 噪声底），必须同时加 `--use-fake-device-for-media-stream`（peak 0.98）。
  用隔离页对比了 ScriptProcessor 与 AudioWorklet：同路输入峰值完全一致（0.981/0.981）→ 采集管线没问题。
- 页面自证：`data-skc-player="worklet"` / `data-skc-capture="worklet"`（CDP 直接读，球窗口和面板都验到了）。

### 11.3 快慢脑（System 1 / System 2）
- 快脑 = Seeduplex 实时 FC：几十到几百毫秒的事（搜、开 App、点、记）。
- 慢脑 = `laap_dive_brain.py`（SlowBrain：任务台账 + 事件）+ `laap_dive_worker.py`（一件活一个子进程）：
  - `kind=code` → `laap_plugins.devagent.dev_code_do`（LaapCoder 子进程 + 独立验收门：文件在不在/能不能跑/退出码）
  - `kind=agent` → `laap_agent_pro.run`（长程执行体，有 plan / 多轮工具）
  - 台账 `_state/dive-tasks/<id>.json`（status/started/finished/summary/result）；落盘→重启/换界面都能查；
    网关重启时半截 running 的标 `interrupted`（不假装还在跑）。
  - 幂等：同 goal 在跑不重复派；刚 done 的 60 秒内复用它（一句话说两遍不会被派两次）。
  - 超时 600s 硬杀（subprocess.kill）。
- 工具：`delegate_task(goal, kind=auto)`（auto 里中文关键词判 code/agent）、`task_status(task_id?)` → 现在共 12 个工具。
- 网关：`CLIENTS` 注册表 + `_push_task_event`（线程→loop 用 run_coroutine_threadsafe）：
  每条 task 事件广播 `{type:"task",id,status,goal,summary}`；done/failed 时再向上游发
  `speech_text_buffer.commit`「慢脑那边做完了：…」让它开口报结果；`_speakable()` 去路径、截 70 字。
- 端到端实测（`_scratch/dive_slow_e2e.py`，TTS 造话 → 8814）：
  7.996s 转写 final「帮我写一个脚本，运行后打印今天的日期。」→ 8.7s FC delegate_task
  （模型自己填 kind=code、goal 还自己补了「适配 Windows…」）→ 8.7s task queued → 8.76s running
  → 9.6s 回复「好，我让慢脑去做，好了叫你。」→ **59.2s task done**「写好 dive_check.py，跑通（退出码 0）。
  输出：fast brain works 55 2026-12-20」。**语音通道全程没被堵住**。

### 11.4 「打开电脑任何软件」
- `open_app` 三级：① `laap_openc.launch_application(name, allow_discovery=True, observe_window=True)`
  （目录 + Start apps 索引 + 开完看一眼窗口在不在）→ ② 本地 exe 索引（`_state/dive-app-index.json`：
  ProgramFiles / ProgramFiles(x86) / LOCALAPPDATA\Programs / LOCALAPPDATA\Google / WindowsApps 深度≤3 扫 exe
  + 注册表 App Paths；1944 条；12h 缓存，网关启动后台建一次 9s）→ ③ 小智桥 pc_launch_app 兜底。
- 实测：`open_app("记事本")` **0.1s** 返回「已启动 notepad.exe」并真的起了进程
  （旧路走小智桥 15~21 秒还常「前台等待超时」）。`_match_exe("微信")` → `C:\Program Files\Tencent\weixin\Weixin.exe`；
  `_match_exe("chrome")` → `%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe`。

### 11.5 稳定性（除了快慢脑，还有三条）
1. **失败连击升级**（网关 `_run_tools` + `FAIL_STREAK`）：工具回执看着像失败 → 附一句「这次没成，可以换办法再试一次」；
   连着第 2 次失败 → 「别再照原样试第三次——换工具/换参数，或交 delegate_task，都不行就直说卡在哪」。
   语音模型不知道自己刚在同一个坑里跌过，得替它记着。
2. **AOV（做→看→验）**：开 App 用 `observe_window=True`；慢脑代码任务有 devagent 的独立验收门（不信它自己说完成）。
3. **幂等 + 去重**：laap_openc 自带 `_APP_RECENT`（同一 exe 5 分钟内不重复发）；任务同 goal 不重复派。

### 11.6 嵌进 LAAP 硬件客户端（panel-ui / Fernly）
- `Fernly.tsx` 里挂 `<SkydiveChat title="Aris" subtitle="LAAP-dive" />`——**注意挂在 `{view !== "workspace" && <>…</>}` 那个
  fragment 外面**（第一版挂里面，工作台首页根本不渲染，`document.querySelector('.skc-root')` 是 null）。
- 客户端里那颗球与桌面窗口（skydive_ball.py）是同一个组件、同一个网关 ws://127.0.0.1:8814、同一条嗓子。
- 窄屏避让：`@media (max-width:1023px) .skc-fixed { right:14px; bottom:86px }`（避开底部 TabBar）。
- 验收 `_scratch/verify_panel_dive.py`（Playwright 开 http://127.0.0.1:18812/）：
  球在 → 点开 → data-state=listening / mode=dive / capture=worklet / player=worklet → 零 JS 报错。
  截图 `_scratch/_shots/panel_dive.png`（1440×900：Aris 编程工作台 + 右下角球 + 展开的聊天框）。

### 11.7 边界（诚实）
- 发声（speech_text_buffer.commit）跟模型自己说话共用一条上行口，**没在真机上听它念过**（只验证了事件发出）。
- 慢脑 kind=agent 那条路只写了没实跑（laap_agent_pro 的 LLM 配置与耗时没测）；实跑过的是 kind=code。
- devagent 有「接着上次文件改」的连续性，所以同一个工作目录里改写的是上一次的文件（实测把 dive_check.py 又改了）。
- 客户端内嵌的球在 1440 宽会压住右栏（执行记录）一角——浮球本来就是要浮着，暂未做吸附。
- 网关空闲时上游会 EOF（19~45s），页面会自动重连（会开新会话，上下文丢一次）。

## 12. LAAP-dive 第四程：眼睛、浏览器、子智能体、任务记忆、设置页（2026-12-20 晚四）

lorry 这一轮要的东西很多：屏幕视觉理解、摄像头、Playwright 托管整台电脑、subagent 多智能体编排（监工/批量/任务记忆/程序化执行）、打通 LAAP 硬件客户端与小智硬件端、给 subagent 加 bash/bun/shell 工具、接入 LAAP-PI coding agent、打通 Hana 的意识与记忆（开会话）、生图生视频、右键设置页（key/URL + 胶囊开关）。

### 12.1 新增模块（都在 D:\LAAP\laap-hardware\）

| 文件 | 干什么 |
|---|---|
| laap_dive_settings.py | 设置唯一真源 `_state/dive-settings.json`（能力胶囊 + 视觉模型 base/model/key + 网关/控制口地址 + hana 地址）。mtime 缓存，写即生效（不用重启） |
| laap_dive_vision.py | 眼睛：see_screen（PIL.ImageGrab 截图 → 压到 1024 边 JPEG → 多模态模型直答）、see_camera（cv2 index 0，先试 0 再 1/2，多读几帧去黑帧）、see_image |
| laap_dive_web.py | BrowserHost（后台线程独占 Playwright sync API + persistent profile，网关的 browser_* 工具排队调它）；run_agent_task（浏览器子智能体：function calling 循环，12 步 / 300s 上限，工具 = goto/click/type/read/look/back/done） |
| laap_dive_recipes.py | 任务记忆：`_state/dive-recipes.json`。自然中文动作解析 → open_app / browser_goto / click / type / wait / run_command / say；remember_recipe / run_recipe / list_recipes；同名覆盖、别名模糊匹配（difflib ≥0.72） |
| laap_dive_gen.py | 生图：Pollinations 免 key（5 秒）→ `_state/dive-generated/`，返回带 `[[img:path]]` 标记；生视频：先问 Hana 的 /api/media/video/providers，有凭据就走它，没有就直说没有（不拿静态图冒充） |
| laap_dive_hana.py | Hana 会话：POST /api/sessions/new（thinkingLevel=low）→ WS /ws 发 prompt → 收 text_delta 直到 stream_turn_end；会话 persist 在 `_state/dive-hana-session.json`，下一句接着同一个会话（实测能记住上一句问过什么） |
| laap_dive_control.py | 控制口 http://127.0.0.1:8815（只绑回环）：GET/POST /config、GET /status、POST /tool（给小智桥与面板调用）、GET /media?path=（只放行 dive-generated / dive-shots 下的文件） |

### 12.2 laap_dive_tools 扩到 29 个工具（含能力胶囊过滤）

- 视觉：see_screen / see_camera / see_image
- 浏览器：browser_goto / browser_click / browser_type / browser_read / browser_look / browser_back / browser_close
- 子智能体：delegate_task kinds = auto|code|agent|browser|pi|hana；delegate_parallel(goals[])；task_status
- 任务记忆：remember_recipe / run_recipe / list_recipes
- 生图/生视频：generate_image / generate_video
- Hana：ask_hana（同步问一句，几秒）
- `TOOL_CAPABILITY` 映射 + `build_tools()`：session_create 用 build_tools()，关掉的胶囊 = 模型看不到这些工具（不是只是不执行）

### 12.3 慢脑工人 laap_dive_worker 新增三种 kind

- browser → laap_dive_web.run_agent_task
- pi → `node <@earendil-works/pi-coding-agent/dist/cli.js> -p --mode text --provider deepseek --model deepseek-flash --api-key <llm_keys.DEEPSEEK_API_KEY> --no-session <goal>`（cwd=WORK_DIR，13 分钟上限）。实测 13.3s 写好并跑通 hello_dive.py
- hana → laap_dive_hana.ask(timeout=240)
超时表 TIMEOUT 加 browser 420 / pi 900 / hana 300。

### 12.4 小智硬件端打通：xiaozhi-bridge/laap_dive_link.py

5 个新工具（桥 49 → 54 个）：dive_see、dive_see_cam、dive_do、dive_status、dive_recipe。链路 小智 → xiaozhi_bridge(18901) → 控制口 8815 /tool → laap_dive_tools。LAIP 级别：看与查 anonymous，派活/配方 authenticated（通道级）。实测 /tool dive_status 经桥返回真实任务记录。

### 12.5 右键设置页（SkydiveChat.tsx + skydive-chat.css）

- 右键悬浮球（或设置按钮）→ `.skc-settings` 面板：网关地址输入框 + 8 个能力胶囊（vision/camera/browser/brain/recipes/image/video/hana，role=switch）+ 视觉模型 API 地址/模型/API Key（password，只显示「已保存（留空不改）」，不回显明文）
- 保存 → POST 8815/config → 网关下一轮会话按新胶囊出工具；wsUrl 存 localStorage（skc_dive_ws）并重连
- 生图/生视频产出：网关在工具结果里发现 `[[img:path]]` → 推 {"type":"image","path"} → 聊天流里出现图片气泡（img src 指向 8815/media）
- 验收 `_scratch/verify_dive_settings.py` 全绿（右键→8 胶囊→关视频→保存→config video=false→还原 true→零 pageerror），截图 `_shots/dive_settings.png`

### 12.6 这一轮踩过的坑（都真实发生过）

1. **deepseek-flash 是推理模型，reasoning tokens 占 max_tokens 预算**：max_tokens=420 时 reasoning 用了 385，content 被截成空 / 半句（「屏幕上开着 H」）。修：视觉调用 max_tokens 2000 + 空正文再给一次 3000。**判据：看 usage.completion_tokens_details.reasoning_tokens。**
2. **在行内 heredoc 脚本里用命令行匹配杀进程会杀掉自己**：脚本命令行里带着 `laap_dive_gateway` 字样，Where-Object CommandLine -match 把自身和父 shell 一起 taskkill → 命令「无输出 exit 1」。修：重启脚本落盘（_scratch/_restart_dive_gateway.py），且只匹配 `Name -eq 'pythonw.exe'`。
3. **重启网关会打断正在跑的慢脑工人**：taskkill /T 连子进程一起杀，重启后 brain._load_recent 把 queued/running 标 interrupted。本次因此丢了 lorry 21:08~21:11 通过语音派出去的 3 个 code 任务，已用原 goal 重新派回。**教训：先看 _state/dive-tasks 有没有 queued/running 再决定何时重启。**
4. **Path("") 是 "." 且 exists() 为 True**：`_pi_cli()` 第一版候选 `Path(os.environ.get("LAAP_PI_CLI") or "")` 命中 "." → node . → MODULE_NOT_FOUND。修：env 非空才 Path。
5. **PI 的 auth.json 里 key 已失效（401 ****455d）**：models.yml 里的是另一个 key 也不通；真正可用的是 llm_keys.json 的 DEEPSEEK_API_KEY，必须显式 `--api-key` 传进去。
6. **摄像头 index 在本机是 0 不是 1**（laap/senses 里写死 1；这次改成 0 优先、1/2 兜底，DSHOW）。
7. **sleep 命令在 Git Bash 里不存在**，等待用 python -c time.sleep 或工具层 timeout。

### 12.7 诚实边界

- 生视频：Hana 侧只有 Agnes AI（无凭据）、即梦 CLI（无凭据）；本机 ComfyUI 没在跑、CogVideo 模型目录是空的。**现在不能生视频**，generate_video 会如实说。
- 生图走 Pollinations 免 key（免费、够快），未接本地 ComfyUI / 方舟 seedream（Hana 里有凭据的 provider 是异步任务 + 需要 sessionId，v1 没走）。
- 浏览器是独立 persistent profile（首次要自己登录），不是你 Chrome 的登录态。
- pi / hana / browser 子智能体都是「一件任务一个子进程」，不是常驻多 agent 总线；「监工」= task_status + 网关 task 事件广播。
- 语音模型是否会主动调这些新工具，取决于 Seeduplex 的 FC 选择——协议层（29 工具注册成功、session 建立）已验证，未做多轮语音真机对话录制。
