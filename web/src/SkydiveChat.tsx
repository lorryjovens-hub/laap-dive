/**
 * Skydive Chat —— 悬浮球（点云球）+ 动效聊天框，并「能感知人说话的声音」。
 *
 * 球体渲染来自 lorry 给的 ai-thinking-orb-and-input.tsx（见 ./skydiveOrb.ts）；
 * 这一层做三件事：
 *   1. 悬浮球：常驻右下角，可点开/收起。四态 idle / listening / thinking / speaking，各有一色。
 *   2. 动效聊天框：气泡弹性入场 + Aris 回复逐字浮现（原件 mo-w 的做法）。
 *   3. 感知声音：getUserMedia → AnalyserNode → RMS 电平 → 驱动球壳亮度/半径；无麦回落确定性模拟电平。
 *
 * 语音回路两条（见下方 useEffect）：
 *   diveUrl 有值 → LAAP-dive 网关（Seeduplex 全双工）：麦克风 16k PCM 持续上行，网关回 24k PCM + 文字事件；
 *   diveUrl 为空 → 旧的一轮一问：录到静音收段 → POST /turn（WAV→Whisper→DeepSeek→TTS）。
 *
 * 纪律：电平是连续值，不进 React state（每帧 setState 会把整棵树重渲染），
 * 只走 ref + CSS 自定义属性 --skc-level。React 只存离散状态（态 / 消息 / 展开）。
 */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
  type ReactNode,
} from "react";
import { createDottedOrb, type DottedOrb } from "./skydiveOrb";
import { createDivePlayer, createDiveCapture } from "./diveAudio";
import { playSfx, type SfxName } from "./diveSfx";
import katex from "katex";
import "katex/dist/katex.min.css";
import type mermaid from "mermaid";
import "./skydive-chat.css";

export type SkydiveChatState = "idle" | "listening" | "thinking" | "speaking";

export interface ChatMessage {
  id: string;
  role: "you" | "aris";
  text: string;
  /** 生图/生视频/录音回复等媒体（由 dive 控制口的 /media 端供） */
  media?: { kind: "image" | "video" | "audio"; path: string };
  /** 研究成稿（探索研究模式）：标题 + 万字级 markdown 正文 */
  doc?: { id: string; title: string; text: string; words?: number; score?: number | null; verdict?: string; path?: string };
  /** 这条是怎么来的：主动观察说的、语音、打字、研究。不填 = 普通对话。 */
  tag?: "proactive" | "voice" | "typed" | "research" | string;
}

/** 右键悬浮球弹的设置页：每个胶囊对应 laap_dive_settings 的 capabilities 一项。 */
const CAP_ITEMS: Array<{ key: string; label: string; hint: string }> = [
  { key: "vision", label: "视觉理解", hint: "看屏幕、看图（多模态模型）" },
  { key: "camera", label: "摄像头", hint: "被要求时拍一张看一眼" },
  { key: "browser", label: "浏览器托管", hint: "Playwright：打开/点击/输入/读/看" },
  { key: "brain", label: "子智能体", hint: "派活、并行、监工" },
  { key: "recipes", label: "任务记忆", hint: "常用任务一句话就程序化执行" },
  { key: "image", label: "生图", hint: "Pollinations 免费图" },
  { key: "video", label: "生视频", hint: "要有可用的视频 provider" },
  { key: "hana", label: "Hana 会话", hint: "问 Hana 里那个完整的 aris" },
  { key: "pi", label: "代码引擎", hint: "写代码/脚本/小工具，交给常驻 PI" },
  { key: "proactive", label: "主动观察", hint: "盯着屏幕，该说话时说一句" },
  { key: "dssearch", label: "DeepSeek 搜索", hint: "官方搜索/抓取 API：实时、权威排序（关 → 退回爬网页）" },
  { key: "dsmedia", label: "DeepSeek 多模态", hint: "OCR / 转写 / 配音走官方 API（关 → 用本地 SenseVoice）" },
];


export const SKYDIVE_CHAT_THEME: Record<SkydiveChatState, { label: string; en: string; tint: string }> = {
  idle: { label: "待机", en: "idle", tint: "#a8e3df" },
  listening: { label: "听", en: "listening", tint: "#a8e3df" },
  thinking: { label: "想", en: "thinking", tint: "#a9a4d6" },
  speaking: { label: "说", en: "speaking", tint: "#d5b7ff" },
};

/** 想的时候轮播的字（原件 COPY.labels 的中文版）。 */
const THINK_WORDS = ["想", "查", "析", "写"];

const SEED: ChatMessage[] = [
  { id: "seed-1", role: "you", text: "在吗？" },
  { id: "seed-2", role: "aris", text: "在。说罢，我听着。" },
];

/** 同一公式见 useVoice.ts：RMS → 0..1。 */
export function rmsToLevel(rms: number) {
  return Math.max(0, Math.min(1, rms * 6));
}

/** Float32 → 16k 单声道（按窗口平均降采样）。 */
function downsample(input: Float32Array, inRate: number, outRate = 16000): Float32Array {
  if (inRate === outRate) return input;
  const ratio = inRate / outRate;
  const step = Math.max(1, Math.floor(ratio));
  const outLen = Math.floor(input.length / ratio);
  const out = new Float32Array(outLen);
  for (let i = 0; i < outLen; i += 1) {
    let sum = 0;
    const start = Math.floor(i * ratio);
    for (let j = 0; j < step; j += 1) sum += input[start + j] || 0;
    out[i] = sum / step;
  }
  return out;
}

/** 16-bit PCM WAV（16k 单声道）—— 服务端 faster-whisper 直接吃。 */
function encodeWav(samples: Float32Array, rate = 16000): Blob {
  const buf = new ArrayBuffer(44 + samples.length * 2);
  const dv = new DataView(buf);
  const put = (off: number, str: string) => {
    for (let i = 0; i < str.length; i += 1) dv.setUint8(off + i, str.charCodeAt(i));
  };
  put(0, "RIFF");
  dv.setUint32(4, 36 + samples.length * 2, true);
  put(8, "WAVE");
  put(12, "fmt ");
  dv.setUint32(16, 16, true);
  dv.setUint16(20, 1, true);
  dv.setUint16(22, 1, true);
  dv.setUint32(24, rate, true);
  dv.setUint32(28, rate * 2, true);
  dv.setUint16(32, 2, true);
  dv.setUint16(34, 16, true);
  put(36, "data");
  dv.setUint32(40, samples.length * 2, true);
  let o = 44;
  for (let i = 0; i < samples.length; i += 1, o += 2) {
    const x = Math.max(-1, Math.min(1, samples[i]));
    dv.setInt16(o, x < 0 ? x * 0x8000 : x * 0x7fff, true);
  }
  return new Blob([buf], { type: "audio/wav" });
}

/** 没麦克风时的确定性模拟电平（听 > 说 > 想 > 待机）。 */
function synthLevel(t: number, state: SkydiveChatState) {
  const [lo, hi] =
    state === "listening" ? [0.2, 0.65] : state === "speaking" ? [0.35, 0.9] : state === "thinking" ? [0.04, 0.14] : [0.03, 0.12];
  const wave = 0.5 + 0.5 * Math.sin(t * 0.006);
  const syllable = 0.55 + 0.45 * Math.abs(Math.sin(t * 0.019));
  return Math.max(0, Math.min(1, lo + (hi - lo) * wave * syllable));
}

type Target = { spin: number; vortex: number; gain: number; floor: number; rad: number; radLevel: number };

const TARGETS: Record<SkydiveChatState, Target> = {
  idle: { spin: 0.22, vortex: 0, gain: 1.0, floor: 0, rad: 0.02, radLevel: 0.14 },
  listening: { spin: 0.45, vortex: 0, gain: 1.06, floor: 0, rad: 0.04, radLevel: 0.4 },
  thinking: { spin: 1.5, vortex: 0.35, gain: 1.2, floor: 0.32, rad: 0.02, radLevel: 0.05 },
  speaking: { spin: 0.7, vortex: 0.1, gain: 1.2, floor: 0.08, rad: 0.05, radLevel: 0.42 },
};

const wait = (ms: number) => new Promise<void>((res) => window.setTimeout(res, ms));

/* ── 日历（历史对话）小工具 ── */
const pad2 = (n: number) => String(n).padStart(2, "0");
const ymd = (y: number, m: number, d: number) => `${y}-${pad2(m)}-${pad2(d)}`;
const SOURCE_LABEL: Record<string, string> = {
  voice: "语音",
  typed: "打字",
  proactive: "主动",
  device: "硬件",
  vault: "旧记",
  screen: "屏幕",
  system: "系统",
  task: "任务",
  lumen: "客户端",
  research: "研究",
};
type CalDayInfo = { count: number; preview?: string; sources?: Record<string, number> };
type CalItem = { id: string; time?: string; role: string; text: string; source?: string };

export interface SkydiveChatProps {
  /** 试不试麦克风（默认 true；浏览器要求手势，所以是在点开球之后才请求）。 */
  mic?: boolean;
  /** 初始消息（不传用内置的问候）。 */
  initialMessages?: ChatMessage[];
  /** 发出去之后拿回复。不传则用内置的演示回复。 */
  onSend?: (text: string) => Promise<string> | string;
  title?: string;
  subtitle?: string;
  /** LAAP-dive 网关（Seeduplex 全双工，ws://127.0.0.1:8814）。传空字符串 → 走旧的 voiceUrl 一轮一问。 */
  diveUrl?: string;
  /** dive 控制口（设置/生图供图）。默认 http://127.0.0.1:8815 */
  controlUrl?: string;
  /** voiceUrl 是旧的「一轮一问」语音服务地址（WAV → Whisper → DeepSeek → TTS）。传空字符串关掉。 */
  voiceUrl?: string;
  /** 固定在右下角（默认 true）。 */
  fixed?: boolean;
  /** 一进页面就展开（默认 false）。 */
  defaultOpen?: boolean;
  className?: string;
  style?: CSSProperties;
}

let msgSeq = 0;
const nextId = (p: string) => `${p}-${Date.now()}-${msgSeq++}`;

/** 本地令牌：悬浮球窗口打开页面时 URL 上带 ?token=…；之后每个请求带 X-Dive-Token，WS 带 ?token=。 */
const diveToken: string = (() => {
  try {
    const q = new URLSearchParams(window.location.search).get("token") || "";
    if (q) {
      window.localStorage.setItem("skc_token", q);
      return q;
    }
    return window.localStorage.getItem("skc_token") || "";
  } catch {
    return "";
  }
})();

const withToken = (url: string) =>
  diveToken ? url + (url.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(diveToken) : url;

/** 调控制口（8815）一律走它：自动带 X-Dive-Token。 */
const apiFetch = (url: string, init?: RequestInit) =>
  fetch(url, {
    ...init,
    headers: { ...(init && init.headers ? (init.headers as Record<string, string>) : {}), ...(diveToken ? { "X-Dive-Token": diveToken } : {}) },
  });

/* ── 轻量 Markdown + 数学公式(KaTeX) + 图(Mermaid) 渲染（研究成稿 / 长回答用） ── */
const MATH_RE = /(\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$\$[\s\S]+?\$\$|\$[^$\n]{1,130}?\$)/;
let _mmdReady = false;
let _mmdMod: Promise<{ default: typeof mermaid }> | null = null;
/** Mermaid 体积大（几十个图种拆包），只有真出现 ```mermaid 块才按需拉 */
async function getMermaid() {
  if (!_mmdMod) _mmdMod = import("mermaid");
  const m = (await _mmdMod).default;
  if (!_mmdReady) {
    m.initialize({
      startOnLoad: false,
      theme: "dark",
      securityLevel: "strict",
      themeVariables: { darkMode: true, background: "#0e1017", primaryColor: "#1b2233", primaryTextColor: "#e9e5f6", lineColor: "#9fe0dc", fontSize: "14px" },
      flowchart: { htmlLabels: false, curve: "basis" },
    });
    _mmdReady = true;
  }
  return m;
}

/** LaTeX → HTML（KaTeX）。失败不炸，回退成行内码 */
function tex(src: string, display: boolean): ReactNode {
  try {
    const html = katex.renderToString(src, { displayMode: display, throwOnError: false, strict: "ignore", trust: false });
    return display ? (
      <span className="skc-tex skc-tex-d" dangerouslySetInnerHTML={{ __html: html }} />
    ) : (
      <span className="skc-tex" dangerouslySetInnerHTML={{ __html: html }} />
    );
  } catch {
    return <code>{src}</code>;
  }
}

/** SVG → PNG dataURL（给「上屏」用：无边框舞台只认图片文件） */
function svgToPng(svg: string): Promise<string> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => {
      try {
        const w = Math.max(200, img.width || 900);
        const h = Math.max(120, img.height || 600);
        const c = document.createElement("canvas");
        c.width = w * 2;
        c.height = h * 2;
        const ctx = c.getContext("2d");
        if (!ctx) throw new Error("no-ctx");
        ctx.fillStyle = "#0e1017";
        ctx.fillRect(0, 0, c.width, c.height);
        ctx.drawImage(img, 0, 0, c.width, c.height);
        resolve(c.toDataURL("image/png"));
      } catch (e) {
        reject(e);
      }
    };
    img.onerror = () => reject(new Error("svg-load-fail"));
    img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
  });
}

/** Mermaid 图：渲染成 SVG；点「上屏」→ 转 PNG → 无边框舞台 */
function Mermaid({ code }: { code: string }) {
  const [svg, setSvg] = useState("");
  const [err, setErr] = useState("");
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const id = "mmd-" + Math.random().toString(36).slice(2, 10);
        const out = await (await getMermaid()).render(id, code);
        if (alive) setSvg(out.svg || "");
      } catch (e) {
        if (alive) setErr(e instanceof Error ? e.message : "图渲染失败");
      }
    })();
    return () => {
      alive = false;
    };
  }, [code]);
  return (
    <span className="skc-mmd">
      {err ? (
        <pre><code>{code}</code></pre>
      ) : (
        <span className="skc-mmd-svg" dangerouslySetInnerHTML={{ __html: svg }} />
      )}
      {svg && (
        <button
          type="button"
          className="skc-media-btn"
          onClick={() => window.dispatchEvent(new CustomEvent("skc-stage-svg", { detail: { svg } }))}
        >
          上屏
        </button>
      )}
    </span>
  );
}

function mdInline(s: string): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)]+\))/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let k = 0;

  /* 行内：先切数学（\(...\)、$$...$$、\(...\)、可疑的 $...$），再切粗体/行内码/链接 */
  const mathSplit = (seg: string): ReactNode[] => {
    if (!seg) return [];
    if (!/\\\(|\\\[|\$\$|\$/.test(seg)) return [seg];
    const parts = seg.split(MATH_RE);
    const nodes: ReactNode[] = [];
    for (const p of parts) {
      if (!p) continue;
      if (p.startsWith("\\(") && p.endsWith("\\)")) nodes.push(tex(p.slice(2, -2), false));
      else if (p.startsWith("\\[") && p.endsWith("\\]")) nodes.push(tex(p.slice(2, -2), true));
      else if (p.startsWith("$$") && p.endsWith("$$")) nodes.push(tex(p.slice(2, -2), true));
      else if (p.startsWith("$") && p.endsWith("$") && p.length > 2) {
        const inner = p.slice(1, -1);
        // 货币的 $5 到 $6 不误判：内容里带运算符/命令，或就是 x / x1 这种单 token，才当公式
        if (/[\\^_=+\-*/<>()]/.test(inner) || /^[A-Za-z][A-Za-z0-9]{0,3}$/.test(inner.trim())) nodes.push(tex(inner, false));
        else nodes.push(p);
      } else nodes.push(p);
    }
    return nodes;
  };

  while ((m = re.exec(s))) {
    if (m.index > last) out.push(...mathSplit(s.slice(last, m.index)));
    const t = m[0];
    if (t.startsWith("**")) out.push(<b key={k++}>{t.slice(2, -2)}</b>);
    else if (t.startsWith("`")) out.push(<code key={k++}>{t.slice(1, -1)}</code>);
    else {
      const mm = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(t);
      out.push(<a key={k++} href={mm?.[2]} target="_blank" rel="noreferrer">{mm?.[1]}</a>);
    }
    last = m.index + t.length;
  }
  if (last < s.length) out.push(...mathSplit(s.slice(last)));
  return out;
}

function Md({ text }: { text: string }) {
  const lines = (text || "").split("\n");
  const out: ReactNode[] = [];
  let list: string[] = [];
  let ordered = false;
  let code: string[] | null = null;
  let codeLang = "";
  let mathBlock: string[] | null = null;
  let key = 0;
  const flush = () => {
    if (!list.length) return;
    const items = list.map((li, i) => <li key={i}>{mdInline(li)}</li>);
    out.push(ordered ? <ol key={key++}>{items}</ol> : <ul key={key++}>{items}</ul>);
    list = [];
  };
  const flushCode = () => {
    const body = code ? code.join("\n") : "";
    if (codeLang === "mermaid") out.push(<Mermaid key={key++} code={body} />);
    else out.push(<pre key={key++}><code>{body}</code></pre>);
    code = null;
    codeLang = "";
  };
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, "");
    const tline = line.trim();
    if (code) {
      if (tline.startsWith("```")) flushCode();
      else code.push(raw);
      continue;
    }
    if (tline.startsWith("```")) {
      flush();
      code = [];
      codeLang = tline.slice(3).trim().toLowerCase();
      continue;
    }
    /* 块级公式：$$ 单独一行开 / 关，或者一行 $$...$$ */
    if (mathBlock) {
      if (tline === "$$") {
        out.push(<p key={key++} className="skc-tex-p">{tex(mathBlock.join("\n"), true)}</p>);
        mathBlock = null;
      } else mathBlock.push(raw);
      continue;
    }
    if (tline === "$$") {
      flush();
      mathBlock = [];
      continue;
    }
    if (tline.startsWith("$$") && tline.endsWith("$$") && tline.length > 4) {
      flush();
      out.push(<p key={key++} className="skc-tex-p">{tex(tline.slice(2, -2), true)}</p>);
      continue;
    }
    if (!tline) {
      flush();
      continue;
    }
    const h = /^(#{1,4})\s+(.*)$/.exec(line);
    if (h) {
      flush();
      out.push(h[1].length <= 2 ? <h3 key={key++}>{mdInline(h[2])}</h3> : <h4 key={key++}>{mdInline(h[2])}</h4>);
      continue;
    }
    if (/^>\s?/.test(line)) {
      flush();
      out.push(<blockquote key={key++}>{mdInline(line.replace(/^>\s?/, ""))}</blockquote>);
      continue;
    }
    if (/^(-{3,}|\*{3,})$/.test(tline)) {
      flush();
      out.push(<hr key={key++} />);
      continue;
    }
    const ul = /^\s*[-*]\s+(.*)$/.exec(line);
    const ol = /^\s*\d+[.)]\s+(.*)$/.exec(line);
    if (ul) {
      if (list.length && ordered) flush();
      ordered = false;
      list.push(ul[1]);
      continue;
    }
    if (ol) {
      if (list.length && !ordered) flush();
      ordered = true;
      list.push(ol[1]);
      continue;
    }
    flush();
    out.push(<p key={key++}>{mdInline(line)}</p>);
  }
  flush();
  if (code) flushCode();
  if (mathBlock) out.push(<p key={key++} className="skc-tex-p">{tex(mathBlock.join("\n"), true)}</p>);
  return <span className="skc-md">{out}</span>;
}
/** 虚拟声卡（VB-Audio CABLE Output / Voicemeeter / 声音映射器 / 立体声混音）—— 选它当麦就是全 0。 */
const isVirtualMicLabel = (s: string) =>
  /(virtual|cable|voicemeeter|vb[-_ ]?audio|sound mapper|mapper|映射器|stereo mix|立体声混音)/i.test(s || "");

export default function SkydiveChat(props: SkydiveChatProps) {
  const {
    mic = true,
    onSend,
    title = "Aris",
    subtitle = "LAAP-dive",
    fixed = true,
    defaultOpen = false,
    className,
    style,
    diveUrl = "ws://127.0.0.1:8814",
    controlUrl = "http://127.0.0.1:8815",
    voiceUrl = "http://127.0.0.1:8813",
  } = props;

  const [open, setOpen] = useState(Boolean(defaultOpen));
  const [state, setState] = useState<SkydiveChatState>("idle");
  const [messages, setMessages] = useState<ChatMessage[]>(() => props.initialMessages ?? SEED);
  const [live, setLive] = useState<{ role: "you" | "aris"; text: string } | null>(null);
  const [value, setValue] = useState("");
  const [micOn, setMicOn] = useState(false);
  const [thinkingWord, setThinkingWord] = useState(0);
  const [revealId, setRevealId] = useState<string | null>(null);
  /** 探索研究模式：打开后发送 → 走 /research（万字级学者稿），不是一次问答 */
  const [researchOn, setResearchOn] = useState(false);
  /** 回复附录音：把文字脑的回答合成一段 wav 当媒体返回来 */
  const [clipOn, setClipOn] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("skc_clip") === "1";
    } catch {
      return false;
    }
  });
  /** 哪些成稿展开了全文 */
  const [docOpen, setDocOpen] = useState<Record<string, boolean>>({});
  /** 上传（图片/录音/视频丢进对话框）忙不忙 */
  const [upBusy, setUpBusy] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  /** 语音连不上的提示：同一条 15s 内只说一次（免得页面重连时刷屏） */
  const lastVoiceErrRef = useRef(0);
  /** 网关的 notice（为什么降级）：同一条只说一次 */
  const lastNoticeRef = useRef("");
  const fileRef = useRef<HTMLInputElement | null>(null);
  /** 已经上屏过的研究编号（轮询 + WS 两条路去重） */
  const docIdsRef = useRef<Set<string>>(new Set());
  /** 正在轮询中的研究：rid → 占位消息 id（WS 推过来时别重复上屏） */
  const researchWaitRef = useRef<Record<string, string>>({});

  // 右键设置页（key / URL / 能力胶囊）
  const [wsUrl, setWsUrl] = useState<string>(() => {
    if (!diveUrl) return "";
    try {
      return window.localStorage.getItem("skc_dive_ws") || diveUrl;
    } catch {
      return diveUrl;
    }
  });
  const [settingsOpen, setSettingsOpen] = useState(false);
  /** 音效开关（点击 / 回应铃音）：localStorage skc_sfx !== "0" 默认开 */
  const [sfxOn, setSfxOn] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("skc_sfx") !== "0";
    } catch {
      return true;
    }
  });
  const sfx = useCallback(
    (n: SfxName) => {
      if (sfxOn) playSfx(n);
    },
    [sfxOn],
  );

  // 来了新的 Aris 消息 → 一声叮咚（打字回复、语音转写、慢脑完成、主动说话都走这条）
  const prevMsgCount = useRef(messages.length);
  useEffect(() => {
    const n = messages.length;
    if (n > prevMsgCount.current) {
      const last = messages[n - 1];
      if (last && last.role === "aris") sfx("receive");
    }
    prevMsgCount.current = n;
  }, [messages, sfx]);
  const [cfgMeta, setCfgMeta] = useState<{
    vision?: { has_key?: boolean };
    voice?: { has_key?: boolean; engine?: string; asr_engine?: string; local_barge_in?: boolean; speculation?: boolean; local?: { ok?: boolean; asr_loaded?: boolean; tts_loaded?: boolean; warming?: boolean; sensevoice_ready?: boolean } };
    laap?: Record<string, boolean>;
    proactive?: Record<string, unknown>;
    models?: { brain?: { base?: string; model?: string }; resolved?: Record<string, { primary?: string | null }> };
  } | null>(null);
  /** 语音引擎：auto 云端优先本地兜底 / cloud 只走云端 / local 只走本机（Qwen3-TTS） */
  const [voiceEngine, setVoiceEngine] = useState("auto");
  /** 转写引擎：auto 有 SenseVoice 模型就用它否则 :8762 / server 只 :8762 / sensevoice 只用 SenseVoice */
  const [asrEngine, setAsrEngine] = useState("auto");
  /** 麦克风：可指定设备（存 localStorage skc_mic_id，空=自动优先真麦）；micRev 变一下重取流 */
  const [micDevices, setMicDevices] = useState<Array<{ id: string; label: string }>>([]);
  const [micName, setMicName] = useState("");
  const [micRev, setMicRev] = useState(0);
  const [micPick, setMicPick] = useState<string>(() => {
    try { return window.localStorage.getItem("skc_mic_id") || ""; } catch { return ""; }
  });
  const [localBargeIn, setLocalBargeIn] = useState(false);
  /** 推测门：半句静音就开始转写+想回答，真静够才放行（pipecat SpeculationGate） */
  const [specOn, setSpecOn] = useState(true);
  // 实时视频（豆包 Seed-Realtime 1.3.0.0）：屏幕帧进语音会话（≤2fps、变帧才发）
  const [rtVideo, setRtVideo] = useState(true);
  const [rtFps, setRtFps] = useState("2");
  const [rtWidth, setRtWidth] = useState("1024");
  const [rtQuality, setRtQuality] = useState("70");
  const [rtOk, setRtOk] = useState(true);
  const [voiceId, setVoiceId] = useState("");
  const [voiceStyle, setVoiceStyle] = useState("default");
  const [voiceSpeed, setVoiceSpeed] = useState("0");
  const [voiceLoud, setVoiceLoud] = useState("0");
  const [voices, setVoices] = useState<Array<{ id: string; name: string; hint: string }>>([]);
  const [providers, setProviders] = useState<Array<{ name: string; base: string; model: string; apply: string; hint: string }>>([]);
  const [modelOpts, setModelOpts] = useState<Record<string, string[]>>({});
  const [styles, setStyles] = useState<Array<{ id: string; name: string; hint: string }>>([]);
  const [laapDraft, setLaapDraft] = useState<{ bridge: boolean; skills: boolean; prefs: boolean }>({ bridge: true, skills: true, prefs: true });
  const [proDraft, setProDraft] = useState<{ enabled: boolean; deep: boolean; judge: boolean }>({ enabled: true, deep: false, judge: true });
  const [capDraft, setCapDraft] = useState<Record<string, boolean>>({});
  const [visionBase, setVisionBase] = useState("");
  const [visionModel, setVisionModel] = useState("");
  const [visionKey, setVisionKey] = useState("");
  const [voiceKey, setVoiceKey] = useState("");
  // 主脑模型（五角色路由 laap_dive_roles：留空 → 本机 qwen4 → 云端备胎）
  const [brainBase, setBrainBase] = useState("");
  const [brainModel, setBrainModel] = useState("");
  const [brainKey, setBrainKey] = useState("");
  // 安全门（laap_dive_guard）：standard / confirm_all / dry_run
  const [guardMode, setGuardMode] = useState("standard");
  const [calmMs, setCalmMs] = useState("300");
  // 代码引擎（laap_dive_code）：常驻 PI RPC 会话，说话就开写
  const [codeOn, setCodeOn] = useState(true);
  const [codeProv, setCodeProv] = useState("deepseek");
  const [codeModel, setCodeModel] = useState("deepseek-flash");
  const [codeKey, setCodeKey] = useState("");
  const [codeMeta, setCodeMeta] = useState<{ has_key?: boolean; alive?: boolean; busy?: boolean }>({});
  // 探索研究模式（laap_dive_research）与无边框舞台（skydive_stage）
  const [rDepth, setRDepth] = useState("standard");
  const [rModel, setRModel] = useState("");
  const [stgOn, setStgOn] = useState(true);
  const [stgTop, setStgTop] = useState(true);
  const [stgSize, setStgSize] = useState("760");
  const [hotOn, setHotOn] = useState(true);
  const [cfgMsg, setCfgMsg] = useState("");
  const [appVer, setAppVer] = useState("");
  const [cfgSaving, setCfgSaving] = useState(false);
  // 透明窗口（pywebview 悬浮球）里 backdrop-filter 会把背后没内容的地方渲成一块白（WebView2 的透明背景
  // 没有 backdrop 可 blur → 拖出一块白矩形）。那是「边缘割裂感」的真因。窗口模式下去掉磨砂、改用实底。
  const [windowSurface, setWindowSurface] = useState(false);
  useEffect(() => {
    const detect = () => setWindowSurface(Boolean((window as unknown as { pywebview?: unknown }).pywebview));
    detect();
    window.addEventListener("pywebviewready", detect);
    return () => window.removeEventListener("pywebviewready", detect);
  }, []);

  /* ── 日历小窗：哪一天聊过什么（dive 账本 + 硬件客户端对话库） ── */
  const NOW = useMemo(() => new Date(), []);
  const [calOpen, setCalOpen] = useState(false);
  const [calY, setCalY] = useState(NOW.getFullYear());
  const [calM, setCalM] = useState(NOW.getMonth() + 1);
  const [calDays, setCalDays] = useState<Record<string, CalDayInfo>>({});
  const [calSel, setCalSel] = useState("");
  const [calItems, setCalItems] = useState<CalItem[]>([]);
  const [calExpanded, setCalExpanded] = useState("");
  const [calBusy, setCalBusy] = useState(false);
  const [calErr, setCalErr] = useState("");
  const todayStr = `${NOW.getFullYear()}-${pad2(NOW.getMonth() + 1)}-${pad2(NOW.getDate())}`;

  const loadMonth = useCallback(
    async (y: number, m: number) => {
      setCalErr("");
      try {
        const r = await apiFetch(`${controlUrl}/history/month?y=${y}&m=${m}`);
        const d = (await r.json()) as { ok?: boolean; days?: Record<string, CalDayInfo> };
        setCalDays(d && d.ok ? d.days || {} : {});
        if (!d || !d.ok) setCalErr("月视图没取到");
      } catch {
        setCalDays({});
        setCalErr("控制口不可达（网关没在跑？）");
      }
    },
    [controlUrl],
  );

  const loadDay = useCallback(
    async (d: string) => {
      setCalSel(d);
      setCalExpanded("");
      setCalBusy(true);
      setCalErr("");
      try {
        const r = await apiFetch(`${controlUrl}/history/day?d=${d}`);
        const j = (await r.json()) as { ok?: boolean; items?: CalItem[] };
        setCalItems(j && j.ok ? j.items || [] : []);
        if (!j || !j.ok) setCalErr("当天记录没取到");
      } catch {
        setCalItems([]);
        setCalErr("控制口不可达（网关没在跑？）");
      } finally {
        setCalBusy(false);
      }
    },
    [controlUrl],
  );

  const toggleCal = useCallback(() => {
    setCalOpen((v) => {
      const nv = !v;
      if (nv) {
        void loadMonth(calY, calM);
        if (!calSel) void loadDay(todayStr);
      }
      return nv;
    });
  }, [calY, calM, calSel, loadMonth, loadDay, todayStr]);

  const calPrev = useCallback(() => {
    if (calM === 1) {
      setCalY(calY - 1);
      setCalM(12);
    } else setCalM(calM - 1);
  }, [calY, calM]);
  const calNext = useCallback(() => {
    if (calM === 12) {
      setCalY(calY + 1);
      setCalM(1);
    } else setCalM(calM + 1);
  }, [calY, calM]);

  useEffect(() => {
    if (calOpen) void loadMonth(calY, calM);
  }, [calOpen, calY, calM, loadMonth]);

  const calCells = useMemo(() => {
    const first = new Date(calY, calM - 1, 1).getDay(); // 0=周日
    const lead = (first + 6) % 7; // 周一开头
    const n = new Date(calY, calM, 0).getDate();
    const out: Array<{ d: number | null; ds: string }> = [];
    for (let i = 0; i < lead; i += 1) out.push({ d: null, ds: "" });
    for (let d = 1; d <= n; d += 1) out.push({ d, ds: ymd(calY, calM, d) });
    while (out.length % 7 !== 0) out.push({ d: null, ds: "" });
    return out;
  }, [calY, calM]);

  const rootRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const streamRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const orbRef = useRef<DottedOrb | null>(null);

  // 连续值：只走 ref + CSS 变量，不进 state
  const levelRef = useRef(0);
  const stateRef = useRef<SkydiveChatState>("idle");
  const micOnRef = useRef(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const voiceUrlRef = useRef(voiceUrl);
  voiceUrlRef.current = voiceUrl;
  const timers = useRef<number[]>([]);

  // 桌面窗口（pywebview）：拖动 + 展开/收起时改窗口大小。浏览器里 window.pywebview 不存在，这里全部空转。
  type PwApi = { drag_move?: (dx: number, dy: number) => void; drag_end?: () => void; set_panel?: (open: boolean, wide?: boolean) => void; quit?: () => void };
  const pwApi = () => (window as unknown as { pywebview?: { api?: PwApi } }).pywebview?.api;
  const dragRef = useRef<{ x: number; y: number; moved: boolean } | null>(null);
  const dragSuppressClick = useRef(false);

  /* 窗口要不要摊开：聊天面板 / 设置页 / 日历 任何一个开着都要够大。
     原先只跟 open 走 —— 球收起（220×220）时右键开设置，面板会被 100vh 压成一条 27px 的
     黑条，球也被 flex 压扁（实测 max-height = 220-214 = 6px）。 */
  const wantBig = open || settingsOpen || calOpen;
  useEffect(() => {
    try {
      pwApi()?.set_panel?.(wantBig, settingsOpen);
    } catch {
      /* not in pywebview */
    }
  }, [wantBig, settingsOpen]);

  useEffect(() => {
    stateRef.current = state;
  }, [state]);
  useEffect(() => {
    micOnRef.current = micOn;
  }, [micOn]);

  /* ───────────────── 球：一个 rAF 驱动球 + 电平 ───────────────── */
  useEffect(() => {
    const canvas = canvasRef.current;
    const root = rootRef.current;
    if (!canvas || !root) return;
    const orb = createDottedOrb(canvas);
    orbRef.current = orb;
    orb.P.alpha = 1;
    orb.P.k = 1;

    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    let raf = 0;
    let last = performance.now();
    let t = 0;

    const tick = (now: number) => {
      const dt = Math.min(0.05, Math.max(0, (now - last) / 1000));
      last = now;
      t += dt;
      const st = stateRef.current;
      const P = orb.P;
      orb.setTint(SKYDIVE_CHAT_THEME[st].tint);

      const raw = micOnRef.current ? Math.max(levelRef.current, synthLevel(t, st) * 0.25) : synthLevel(t, st);
      P.level += (raw - P.level) * Math.min(1, dt * 12);

      const ease = (cur: number, tgt: number) => cur + (tgt - cur) * Math.min(1, dt * 5);
      const tg = TARGETS[st];
      P.k = ease(P.k, 1);
      P.alpha = ease(P.alpha, 1);
      P.spin = ease(P.spin, tg.spin);
      P.vortex = ease(P.vortex, tg.vortex);
      P.gain = ease(P.gain, tg.gain);
      P.floor = ease(P.floor, tg.floor);
      P.rad = ease(P.rad, tg.rad + tg.radLevel * P.level);
      P.sweep = st === "thinking" ? 0.5 + 0.45 * Math.sin(t * 3.0) : ease(P.sweep, 0);

      if (reduced?.matches) {
        // 降级：只画一帧稳态，不跑 rAF 动画（电平仍写进 CSS 变量供仪表用）
        orb.draw(0.016);
      } else {
        orb.draw(dt);
      }
      root.style.setProperty("--skc-level", P.level.toFixed(3));
      if (!reduced?.matches) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(raf);
      orb.destroy();
      orbRef.current = null;
    };
  }, []);

  /* ───────────────── 麦克风 + 语音回路（全双工 / 一轮一问） ───────────────── */
  useEffect(() => {
    if (!open || !mic) return;
    let dead = false;
    let stream: MediaStream | null = null;
    let raf = 0;
    let ac: AudioContext | null = null; // 路 B（一轮一问）的采集上下文；路 A 的上下文在 kills 里关
    const kills: Array<() => void> = [];

    (async () => {
      try {
        if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) throw new Error("mic-unavailable");
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true },
        });
        if (dead) {
          stream.getTracks().forEach((tr) => tr.stop());
          return;
        }

        /* 选麦：指定过就用指定的；没指定而系统默认是虚拟声卡（CABLE Output / Voicemeeter 这类天生静音）
           就换成第一只真麦。2026-12-22 踩过：Windows 默认输入变成 CABLE Output，界面「全双工」却发了一堆 0。 */
        try {
          const list = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput");
          setMicDevices(list.map((d) => ({ id: d.deviceId, label: d.label || "（未命名设备）" })));
          const labelOf = (id: string) => list.find((d) => d.deviceId === id)?.label || "";
          const curId = stream.getAudioTracks()[0]?.getSettings?.().deviceId || "";
          let want = "";
          try { want = window.localStorage.getItem("skc_mic_id") || ""; } catch { /* ignore */ }
          const hasWant = Boolean(want) && list.some((d) => d.deviceId === want);
          if ((hasWant && want !== curId) || (!hasWant && isVirtualMicLabel(labelOf(curId)))) {
            const target = hasWant ? want : list.find((d) => d.label && !isVirtualMicLabel(d.label))?.deviceId || "";
            if (target && target !== curId) {
              const st2 = await navigator.mediaDevices.getUserMedia({
                audio: { deviceId: { exact: target }, echoCancellation: true, noiseSuppression: true },
              });
              stream.getTracks().forEach((tr) => tr.stop());
              stream = st2;
            }
          }
          const finalId = stream.getAudioTracks()[0]?.getSettings?.().deviceId || "";
          setMicName(labelOf(finalId));
        } catch { /* 枚举/切换失败就用现有的流，不挡主流程 */ }

        const Ctor =
          window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
        if (!Ctor) throw new Error("no-audiocontext");

        /* ══════════ 路 A：LAAP-dive 网关（Seeduplex 全双工） ══════════ */
        if (wsUrl) {
          const ac = new Ctor({ sampleRate: 16000 });
          const an = ac.createAnalyser();
          an.fftSize = 1024;
          const srcNode = ac.createMediaStreamSource(stream);
          srcNode.connect(an);
          const zero = ac.createGain();
          zero.gain.value = 0;
          an.connect(zero);
          zero.connect(ac.destination);
          const buf = new Float32Array(an.fftSize);

          // 播放上下文：24k 专属。优先 AudioWorklet（音频线程 FIFO + 80ms 预缓冲），
          // 拿不到 worklet 才回落到老的 AudioBuffer 排队。
          const playCtx = new Ctor({ sampleRate: 24000 });
          let player: Awaited<ReturnType<typeof createDivePlayer>> | null = null;
          let head = 0;
          const playing = new Set<AudioBufferSourceNode>();
          const pushPcm = (ab: ArrayBuffer) => {
            const i16 = new Int16Array(ab);
            if (!i16.length) return;
            const f32 = new Float32Array(i16.length);
            for (let i = 0; i < i16.length; i += 1) f32[i] = i16[i] / 32768;
            if (player) {
              player.push(f32);
              return;
            }
            const abf = playCtx.createBuffer(1, f32.length, 24000);
            abf.getChannelData(0).set(f32);
            const node = playCtx.createBufferSource();
            node.buffer = abf;
            node.connect(playCtx.destination);
            const now = playCtx.currentTime;
            if (head < now + 0.02) head = now + 0.04;
            node.start(head);
            head += abf.duration;
            playing.add(node);
            node.onended = () => {
              playing.delete(node);
            };
            if (playCtx.state === "suspended") void playCtx.resume().catch(() => undefined);
          };
          const flushPlayback = () => {
            if (player) {
              player.flush();
              return;
            }
            playing.forEach((n) => {
              try {
                n.stop();
              } catch {
                /* already stopped */
              }
            });
            playing.clear();
            head = 0;
          };

          let ws: WebSocket | null = null;
          let retry = 0;
          let retryTimer = 0;

          const onMessage = (ev: MessageEvent) => {
            if (typeof ev.data !== "string") {
              pushPcm(ev.data as ArrayBuffer);
              return;
            }
            let m: { type?: string; [k: string]: unknown };
            try {
              m = JSON.parse(ev.data) as { type?: string; [k: string]: unknown };
            } catch {
              return;
            }
            if (m.type === "ready") {
              setState("listening");
            } else if (m.type === "state") {
              const s = String(m.state || "") as SkydiveChatState;
              if (s === "listening" || s === "thinking" || s === "speaking") setState(s);
            } else if (m.type === "canceled" || m.type === "flush") {
              flushPlayback(); // 被打断：还没播完的旧音频直接丢
            } else if (m.type === "transcript") {
              const t = String(m.text || "");
              if (m.final) {
                if (t) setMessages((prev) => [...prev, { id: nextId("you"), role: "you", text: t }]);
                setLive(null);
              } else if (t) {
                setLive({ role: "you", text: t });
              }
            } else if (m.type === "reply") {
              const d = String(m.delta || "");
              if (!d) return;
              setLive((cur) => (cur && cur.role === "aris" ? { role: "aris", text: cur.text + d } : { role: "aris", text: d }));
            } else if (m.type === "reply_done") {
              const t = String(m.text || "").trim();
              setLive(null);
              if (t) {
                const rid = nextId("aris");
                setMessages((prev) => [...prev, { id: rid, role: "aris", text: t }]);
                setRevealId(rid);
              }
            } else if (m.type === "tool") {
              const names = Array.isArray(m.names) ? (m.names as string[]) : [];
              if (names.length) setLive({ role: "aris", text: `用 ${names.join(" + ")} 办着呢…` });
            } else if (m.type === "task") {
              // 慢脑（后台子进程）的任务事件：接过去了 / 做完了 / 没做成
              const st = String(m.status || "");
              const g = String(m.goal || "");
              const sm = String(m.summary || "");
              const tid = nextId("note");
              if (st === "queued" || st === "running") {
                setMessages((prev) => [...prev, { id: tid, role: "aris", text: `慢脑接过去了：${g}` }]);
              } else if (st === "done") {
                setMessages((prev) => [...prev, { id: tid, role: "aris", text: `慢脑做完了：${sm || g}` }]);
              } else if (st === "partial") {
                setMessages((prev) => [...prev, { id: tid, role: "aris", text: `执行结束，结果待核验：${sm || g}` }]);
              } else if (st === "unconfirmed") {
                setMessages((prev) => [...prev, { id: tid, role: "aris", text: `任务结果未确认：${sm || g}` }]);
              } else if (st === "aborted") {
                setMessages((prev) => [...prev, { id: tid, role: "aris", text: `任务已停止：${sm || g}` }]);
              } else if (st === "failed" || st === "timeout") {
                setMessages((prev) => [...prev, { id: tid, role: "aris", text: `慢脑没做成：${sm || g}` }]);
              }
            } else if (m.type === "proactive") {
              // 主动观察开口：没有 lorry 说话，我自己决定说了一句
              const t = String(m.text || "").trim();
              if (t) {
                const pid = nextId("note");
                setMessages((prev) => [...prev, { id: pid, role: "aris", text: t, tag: "proactive" }]);
                setRevealId(pid);
                const back = window.setTimeout(() => setState(micOnRef.current ? "listening" : "idle"), Array.from(t).length * 18 + 900);
                timers.current.push(back);
              }
            } else if (m.type === "research_done" || m.type === "research_failed") {
              // 研究成稿（可能是语音/工具 deep_research 开的那篇）：轮询已经展示过的就跳过
              const rid = String(m.id || "");
              if (!rid || docIdsRef.current.has(rid)) return;
              if (researchWaitRef.current[rid]) return; // 轮询那条路在看着，别重复上屏
              if (m.type === "research_failed") {
                docIdsRef.current.add(rid);
                setMessages((prev) => [...prev, { id: nextId("note"), role: "aris", text: "那篇研究没做成：" + String(m.error || "") }]);
                return;
              }
              docIdsRef.current.add(rid);
              void (async () => {
                try {
                  const r = await apiFetch(controlUrl + "/research?id=" + encodeURIComponent(rid));
                  const d = (await r.json()) as { ok?: boolean; title?: string; text?: string; words?: number; score?: number | null; verdict?: string; path?: string };
                  if (d && d.ok && d.text) {
                    setMessages((prev) => [
                      ...prev,
                      {
                        id: nextId("doc"),
                        role: "aris",
                        text: d.verdict || "稿子写完了。",
                        tag: "research",
                        doc: { id: rid, title: d.title || "研究稿", text: d.text, words: d.words, score: d.score ?? null, verdict: d.verdict, path: d.path },
                      },
                    ]);
                  }
                } catch {
                  /* 下次轮询/刷新还能看 */
                }
              })();
            } else if (m.type === "image" || m.type === "video") {
              const path = String(m.path || "");
              if (path) {
                const kind = m.type === "video" ? "video" : "image";
                setMessages((prev) => [...prev, { id: nextId(kind), role: "aris", text: kind === "video" ? "视频做好了，你看看。" : "图做好了。", media: { kind, path } }]);
              }
            } else if (m.type === "notice") {
              // 网关的「为什么降级」：云端被拒（403 / 资源没授权）→ 已切本机语音。同一条只说一次。
              const msg = String(m.message || "").trim();
              if (msg && msg !== lastNoticeRef.current) {
                lastNoticeRef.current = msg;
                setMessages((prev) => [...prev, { id: nextId("note"), role: "aris", text: msg }]);
              }
            } else if (m.type === "error") {
              console.warn("[laap-dive]", m.message);
              const msg = String(m.message || "").trim();
              const now = Date.now();
              if (msg && now - lastVoiceErrRef.current > 15000) {
                lastVoiceErrRef.current = now;
                setMessages((prev) => [...prev, { id: nextId("verr"), role: "aris", text: `语音连不上：${msg}` }]);
              }
            }
          };

          const connect = () => {
            if (dead) return;
            const sock = new WebSocket(withToken(wsUrl));
            sock.binaryType = "arraybuffer";
            sock.onmessage = onMessage;
            sock.onopen = () => {
              retry = 0;
            };
            sock.onclose = () => {
              if (dead || ws !== sock) return;
              ws = null;
              setState("idle");
              flushPlayback();
              retry += 1;
              retryTimer = window.setTimeout(connect, Math.min(4000, 400 * retry));
            };
            ws = sock;
          };

          // 采集：AudioWorklet（音频线程攒 20ms/320 样本直接推出来）——主线程只负责转发。
          let capNode: Awaited<ReturnType<typeof createDiveCapture>> | null = null;
          void (async () => {
            try {
              player = await createDivePlayer(playCtx);
            } catch {
              player = null;
            }
            if (player) rootRef.current?.setAttribute("data-skc-player", "worklet");
            if (dead) return;
            try {
              const cap = await createDiveCapture(ac, (pcm) => {
                if (!dead && ws && ws.readyState === WebSocket.OPEN) ws.send(pcm);
              });
              if (cap) {
                srcNode.connect(cap.node);
                cap.node.connect(zero);
                capNode = cap;
                rootRef.current?.setAttribute("data-skc-capture", "worklet");
                return;
              }
            } catch {
              /* 回落 ScriptProcessor */
            }
            // 兜底：ScriptProcessor 采集 + 20ms 定时补发（老办法）
            const proc = ac.createScriptProcessor(1024, 1, 1);
            let pending = new Int16Array(0);
            proc.onaudioprocess = (ev) => {
              if (dead) return;
              const f = ev.inputBuffer.getChannelData(0);
              const merged = new Int16Array(pending.length + f.length);
              merged.set(pending, 0);
              for (let i = 0; i < f.length; i += 1) {
                const x = Math.max(-1, Math.min(1, f[i]));
                merged[pending.length + i] = x < 0 ? x * 0x8000 : x * 0x7fff;
              }
              pending = merged;
            };
            srcNode.connect(proc);
            proc.connect(zero);
            const pacer = window.setInterval(() => {
              if (!ws || ws.readyState !== WebSocket.OPEN) return;
              while (pending.length >= 320) {
                const out = pending.slice(0, 320);
                pending = pending.slice(320);
                ws.send(out.buffer);
              }
            }, 20);
            kills.push(() => {
              window.clearInterval(pacer);
              proc.onaudioprocess = null;
            });
          })();

          connect();

          setMicOn(true);
          setState("listening");

          const loop = () => {
            if (dead) return;
            an.getFloatTimeDomainData(buf);
            let sum = 0;
            for (let i = 0; i < buf.length; i += 1) sum += buf[i] * buf[i];
            levelRef.current = rmsToLevel(Math.sqrt(sum / buf.length));
            raf = requestAnimationFrame(loop);
          };
          raf = requestAnimationFrame(loop);

          kills.push(() => {
            window.clearTimeout(retryTimer);
            capNode?.stop();
            capNode = null;
            try {
              ws?.close();
            } catch {
              /* ignore */
            }
            ws = null;
            flushPlayback();
            void ac.close().catch(() => undefined);
            void playCtx.close().catch(() => undefined);
          });
          return;
        }

        /* ══════════ 路 B：旧的一轮一问（WAV → /turn → TTS） ══════════ */
        ac = new Ctor();
        const an = ac.createAnalyser();
        an.fftSize = 1024;
        const srcNode = ac.createMediaStreamSource(stream);
        srcNode.connect(an); // 不接 destination：只听不回放（电平用）
        const buf = new Float32Array(an.fftSize);

        /* ── 语音回路：ScriptProcessor 收原始样本 → 能量 VAD → POST /turn ──
         * 录的时候把样本堆进 chunks；安静 0.8s 或满 30s 就收尾。
         * 播报期间若电平很大（你在说话）就打断播放 → barge-in。*/
        const proc = ac.createScriptProcessor(2048, 1, 1);
        const silent = ac.createGain();
        silent.gain.value = 0;
        srcNode.connect(proc);
        proc.connect(silent);
        silent.connect(ac.destination); // Chrome 要接到 destination 才会回调，gain 0 不出声
        let chunks: Float32Array[] = [];
        let recording = false;
        let loud = 0;
        let quiet = 0;
        let harsh = 0;
        let recStart = 0;
        const sampleRate = ac.sampleRate;
        const voiceOn = () => Boolean(voiceUrlRef.current);
        proc.onaudioprocess = (ev) => {
          if (recording) chunks.push(new Float32Array(ev.inputBuffer.getChannelData(0)));
        };

        setMicOn(true);
        if (stateRef.current === "idle") setState("listening"); // 麦开了就是「听」
        const loop = () => {
          if (dead) return;
          an.getFloatTimeDomainData(buf);
          let sum = 0;
          for (let i = 0; i < buf.length; i += 1) sum += buf[i] * buf[i];
          const lvl = rmsToLevel(Math.sqrt(sum / buf.length));
          levelRef.current = lvl;

          const au = audioRef.current;
          if (au && !au.paused && lvl > 0.45) {
            harsh += 1;
            if (harsh > 5) {
              au.pause();
              audioRef.current = null;
              harsh = 0;
              setState("listening");
            }
          } else {
            harsh = 0;
          }

          if (voiceOn() && stateRef.current === "listening" && !audioRef.current) {
            if (!recording) {
              if (lvl > 0.1) {
                loud += 1;
                if (loud >= 4) {
                  recording = true;
                  chunks = [];
                  quiet = 0;
                  loud = 0;
                  recStart = performance.now();
                }
              } else {
                loud = 0;
              }
            } else {
              // 静音 0.8s 就收尾；最长 10s（实测 30s 的长录音会把 whisper 内存吃爆，服务端直接挂）
              if (lvl < 0.05) quiet += 1;
              else quiet = 0;
              if (quiet > 50 || performance.now() - recStart > 10000) {
                recording = false;
                void sendVoice();
              }
            }
          }
          raf = requestAnimationFrame(loop);
        };

        const sendVoice = async () => {
          const total = chunks.reduce((n, c) => n + c.length, 0);
          const parts = chunks;
          chunks = [];
          if (total < sampleRate * 0.3) {
            setState("listening");
            return;
          }
          const merged = new Float32Array(total);
          let off = 0;
          for (const c of parts) {
            merged.set(c, off);
            off += c.length;
          }
          const wav = encodeWav(downsample(merged, sampleRate), 16000);
          setState("thinking");
          try {
            const res = await fetch(voiceUrlRef.current + "/turn", {
              method: "POST",
              body: wav,
              headers: { "Content-Type": "audio/wav" },
            }).then((r) => r.json());
            if (dead) return;
            if (!res?.ok) {
              setState("listening");
              return;
            }
            const uid = nextId("you");
            const rid = nextId("aris");
            setMessages((prev) => [
              ...prev,
              { id: uid, role: "you", text: String(res.user || "") },
              { id: rid, role: "aris", text: String(res.reply || "") },
            ]);
            setRevealId(rid);
            setState("speaking");
            const audio = new Audio(voiceUrlRef.current + res.audio);
            audioRef.current = audio;
            audio.onended = () => {
              if (audioRef.current === audio) audioRef.current = null;
              if (!dead) setState((s) => (s === "speaking" ? "listening" : s));
            };
            void audio.play().catch(() => undefined);
          } catch {
            if (!dead) setState("listening");
          }
        };

        raf = requestAnimationFrame(loop);
      } catch {
        if (!dead) setMicOn(false); // 拒授权 / 无设备：回落模拟电平
      }
    })();

    return () => {
      dead = true;
      cancelAnimationFrame(raf);
      for (const k of kills) {
        try {
          k();
        } catch {
          /* ignore */
        }
      }
      audioRef.current?.pause();
      audioRef.current = null;
      void ac?.close().catch(() => undefined);
      stream?.getTracks().forEach((tr) => tr.stop());
      setMicOn(false);
      setLive(null);
      levelRef.current = 0;
    };
  }, [open, mic, wsUrl, micRev]);

  /* ───────────────── 想的时候轮播字 ───────────────── */
  useEffect(() => {
    if (state !== "thinking") return;
    const id = window.setInterval(() => setThinkingWord((i) => (i + 1) % THINK_WORDS.length), 900);
    return () => window.clearInterval(id);
  }, [state]);

  /* ───────────────── 打开 / 收起 ───────────────── */
  const toggle = useCallback(() => {
    setOpen((v) => {
      const next = !v;
      if (next) window.setTimeout(() => inputRef.current?.focus({ preventScroll: true }), 60);
      return next;
    });
  }, []);

  // 收起时把「听」态收回到待机
  useEffect(() => {
    if (!open && state === "listening") setState("idle");
  }, [open, state]);

  /* ───────────────── 消息流自动滚到底 ───────────────── */
  useEffect(() => {
    const el = streamRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages, state, revealId, live]);

  /* ───────────────── 媒体跨端共用 ───────────────── */
  const mediaUrl = useCallback((p: string) => withToken(`${controlUrl}/media?path=${encodeURIComponent(p)}`), [controlUrl]);
  /** 把一段图/视频/录音放到屏幕上（无边框舞台） */
  const stagePath = useCallback(
    async (path: string, kind?: string) => {
      try {
        await apiFetch(controlUrl + "/stage", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path, kind: kind || "" }),
        });
      } catch {
        /* 舞台没起也不影响对话框里的展示 */
      }
    },
    [controlUrl],
  );

  /* ───── 公式/图「上屏」：SVG → PNG → 上传 → 无边框舞台 ───── */
  useEffect(() => {
    const onSvg = async (ev: Event) => {
      const svg = (ev as CustomEvent<{ svg?: string }>).detail?.svg || "";
      if (!svg) return;
      try {
        const dataUrl = await svgToPng(svg);
        const r = await apiFetch(controlUrl + "/media/upload", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ b64: dataUrl, name: "diagram.png" }),
        });
        const d = (await r.json()) as { ok?: boolean; path?: string };
        if (d?.ok && d.path) await stagePath(d.path, "image");
      } catch {
        /* 上屏失败不影响正文 */
      }
    };
    window.addEventListener("skc-stage-svg", onSvg);
    return () => window.removeEventListener("skc-stage-svg", onSvg);
  }, [controlUrl, stagePath]);

  /* ───────────────── 发送（打字） ───────────────── */
  type SayResult = { reply: string; media?: Array<{ kind: string; path: string }> };
  const defaultReply = async (text: string): Promise<SayResult> => {
    // 文字走控制口的文字脑（同一个人，带工具；不是模型只有语音那边有）。控制口不可达才回一句兼容话。
    try {
      const r = await apiFetch(controlUrl + "/say", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, clip: clipOn }),
      });
      const d = (await r.json()) as {
        ok?: boolean;
        reply?: string;
        error?: string;
        media?: Array<{ kind: string; path: string }>;
      };
      if (d && d.reply) return { reply: d.reply, media: Array.isArray(d.media) ? d.media : undefined };
      return { reply: d && d.error ? `没答上来：${d.error}` : "我这会儿没接上。再说一次试试？" };
    } catch {
      return { reply: diveUrl ? "控制口没开（文字脑起不来）——语音通道还在，直接说话我听着。" : `我听见了：${text}。` };
    }
  };

  const normalizeSay = (r: string | SayResult): SayResult => (typeof r === "string" ? { reply: r } : r);

  /** 把一条普通回复（可能带媒体）推上消息流 */
  const pushReply = useCallback(
    (res: SayResult) => {
      const body = (res.reply || "……").trim() || "……";
      const rid = nextId("aris");
      const medias = (res.media || []).filter((x) => x && x.path);
      if (medias.length) {
        setMessages((prev) => [
          ...prev,
          ...medias.map((md, i) => ({
            id: i === 0 ? rid : nextId("aris"),
            role: "aris" as const,
            text: i === 0 ? body : "",
            media: {
              kind: (md.kind === "video" ? "video" : md.kind === "audio" ? "audio" : "image") as "image" | "video" | "audio",
              path: md.path,
            },
          })),
        ]);
      } else {
        setMessages((prev) => [...prev, { id: rid, role: "aris", text: body }]);
      }
      setRevealId(rid);
      const ms = Math.min(4000, Array.from(body).length * 18 + 700);
      const id = window.setTimeout(() => {
        setState(micOnRef.current ? "listening" : "idle");
      }, ms);
      timers.current.push(id);
    },
    [sfx],
  );

  /* ───────────────── 探索研究模式（探针式进展 → 万字成稿） ───────────────── */
  const pollResearch = useCallback(
    async (rid: string, mid: string) => {
      for (let i = 0; i < 500; i++) {
        await wait(1400);
        try {
          const r = await apiFetch(controlUrl + "/research?id=" + encodeURIComponent(rid));
          const d = (await r.json()) as {
            ok?: boolean;
            status?: string;
            stage?: string;
            progress?: number;
            title?: string;
            text?: string;
            path?: string;
            words?: number;
            score?: number | null;
            verdict?: string;
            error?: string;
          };
          if (!d || !d.ok) continue;
          if (d.status === "done") {
            const doc = {
              id: rid,
              title: d.title || "研究稿",
              text: d.text || "",
              words: d.words,
              score: d.score ?? null,
              verdict: d.verdict,
              path: d.path,
            };
            setMessages((prev) => prev.map((m) => (m.id === mid ? { ...m, text: d.verdict || "稿子写完了。", doc } : m)));
            docIdsRef.current.add(rid);
            delete researchWaitRef.current[rid];
            setState(micOnRef.current ? "listening" : "idle");
            return;
          }
          if (d.status === "failed") {
            setMessages((prev) => prev.map((m) => (m.id === mid ? { ...m, text: "研究没做成：" + (d.error || "未知原因") } : m)));
            setState(micOnRef.current ? "listening" : "idle");
            return;
          }
          const pct = Math.round((d.progress || 0) * 100);
          setMessages((prev) =>
            prev.map((m) => (m.id === mid ? { ...m, text: `研究进行中 · ${d.stage || "…"}（${pct}%）` } : m)),
          );
        } catch {
          /* 控制口偷懒时重试 */
        }
      }
    },
    [controlUrl],
  );

  const startResearch = useCallback(
    async (q: string) => {
      const mid = nextId("doc");
      setState("thinking");
      setMessages((prev) => [
        ...prev,
        { id: mid, role: "aris", text: "开题中…", tag: "research" },
      ]);
      try {
        const r = await apiFetch(controlUrl + "/research", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ q }),
        });
        const d = (await r.json()) as { ok?: boolean; id?: string; error?: string };
        if (!d.ok || !d.id) {
          setMessages((prev) => prev.map((m) => (m.id === mid ? { ...m, text: "没开成：" + (d.error || "控制口没回") } : m)));
          setState(micOnRef.current ? "listening" : "idle");
          return;
        }
        setMessages((prev) => prev.map((m) => (m.id === mid ? { ...m, text: "已开题（" + d.id + "）· 立题中…" } : m)));
        researchWaitRef.current[d.id] = mid;
        void pollResearch(d.id, mid);
      } catch {
        setMessages((prev) => prev.map((m) => (m.id === mid ? { ...m, text: "控制口不可达，研究没开成。" } : m)));
        setState(micOnRef.current ? "listening" : "idle");
      }
    },
    [controlUrl, pollResearch],
  );

  const send = useCallback(
    async (raw: string) => {
      const text = raw.trim();
      if (!text) return;
      setValue("");
      sfx("send");
      const uid = nextId("you");
      setMessages((prev) => [...prev, { id: uid, role: "you", text }]);
      if (researchOn && !onSend) {
        void startResearch(text);
        return;
      }
      setState("thinking");
      try {
        const r = await Promise.resolve((onSend ?? defaultReply)(text));
        pushReply(normalizeSay(r));
        setState("speaking");
      } catch {
        const eid = nextId("aris");
        setMessages((prev) => [...prev, { id: eid, role: "aris", text: "我这会儿没接上。再说一次试试？" }]);
        setRevealId(eid);
        setState(micOnRef.current ? "listening" : "idle");
      }
    },
    [onSend, sfx, researchOn, pushReply, startResearch],
  );

  /* ───────────────── 上传（图/录音/视频丢进对话框） ───────────────── */
  const uploadFile = useCallback(
    async (file: File) => {
      if (!file || upBusy) return;
      setUpBusy(true);
      try {
        const b64 = await new Promise<string>((res, rej) => {
          const fr = new FileReader();
          fr.onload = () => res(String(fr.result || ""));
          fr.onerror = () => rej(new Error("read fail"));
          fr.readAsDataURL(file);
        });
        const r = await apiFetch(controlUrl + "/media/upload", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: file.name, b64 }),
        });
        const d = (await r.json()) as {
          ok?: boolean;
          path?: string;
          kind?: "image" | "video" | "audio";
          error?: string;
          preview?: string;
          frames?: string[];
          duration_s?: number;
          text?: string;
        };
        if (!d.ok || !d.path) {
          setMessages((prev) => [...prev, { id: nextId("aris"), role: "aris", text: "这个文件没传上去：" + (d.error || "未知") }]);
          return;
        }
        const kind = d.kind || "image";
        const uid = nextId("you");
        setMessages((prev) => [
          ...prev,
          { id: uid, role: "you", text: kind === "audio" ? "（发了段录音）" : kind === "video" ? "（发了段视频）" : "（发了张图）", media: { kind, path: d.path! } },
        ]);
        if (kind === "image") {
          // 图：让文字脑用 see_image 看一眼再说
          setState("thinking");
          void (async () => {
            const res = await defaultReply(`我刚发了一张图，路径：${d.path}。先用 see_image 看一下，然后告诉我你看到了什么、我怎么看。`);
            pushReply(normalizeSay(res));
            setState("speaking");
          })();
        } else if (kind === "video") {
          // 视频：后端抽了 3 帧拼成预览图，让文字脑看一下再说话
          setState("thinking");
          const dur = d.duration_s ? `${d.duration_s} 秒` : "一段";
          const look = d.preview || (d.frames && d.frames[0]) || d.path;
          void (async () => {
            const res = await defaultReply(
              `我刚发了一段视频（${dur}），路径：${d.path}。这是从视频里抽的帧图：${look}。先用 see_image 看一下，然后告诉我里面发生了什么。`,
            );
            pushReply(normalizeSay(res));
            setState("speaking");
          })();
        }
      } catch {
        setMessages((prev) => [...prev, { id: nextId("aris"), role: "aris", text: "上传失败（控制口不可达？）" }]);
      } finally {
        setUpBusy(false);
      }
    },
    [controlUrl, upBusy, defaultReply, pushReply],
  );

  useEffect(
    () => () => {
      timers.current.forEach((id) => window.clearTimeout(id));
    },
    [],
  );

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void send(value);
  };

  /* ────── 模型清单下拉：后端用当前 base+key 去问 /models（拿不到就回兜底候选） ── */
  const loadModels = useCallback(
    async (role: string, refresh = false) => {
      try {
        const r = await apiFetch(controlUrl + "/models?role=" + encodeURIComponent(role) + (refresh ? "&refresh=1" : ""));
        const d = (await r.json()) as { ok?: boolean; models?: string[] };
        if (d && Array.isArray(d.models)) {
          setModelOpts((prev) => ({ ...prev, [role]: d.models as string[] }));
        }
      } catch {
        /* 取不到就保持旧列表 */
      }
    },
    [controlUrl],
  );

  /* ────── 设置页里的「去申请」：请控制口用系统浏览器打开申请页 ── */
  const openExt = useCallback(
    (url: string) => {
      try {
        void apiFetch(controlUrl + "/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url }),
        }).catch(() => {});
      } catch {
        /* ignore */
      }
    },
    [controlUrl],
  );

  /* ───────────────── 右键设置页 ──────────────── */
  const openSettings = useCallback(async () => {
    setSettingsOpen(true);
    setCfgMsg("");
    try {
      const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput");
      if (devs.length) setMicDevices(devs.map((d) => ({ id: d.deviceId, label: d.label || "（未命名设备）" })));
    } catch { /* ignore */ }
    try {
      const r = await apiFetch(controlUrl + "/config");
      const d = (await r.json()) as {
        capabilities?: Record<string, boolean>;
        vision?: { base?: string; model?: string; has_key?: boolean };
        voice?: { has_key?: boolean; engine?: string; asr_engine?: string; local_barge_in?: boolean; speculation?: boolean; local?: { ok?: boolean; asr_loaded?: boolean; tts_loaded?: boolean; warming?: boolean; sensevoice_ready?: boolean } };
        laap?: Record<string, boolean>;
        proactive?: Record<string, unknown>;
        models?: { brain?: { base?: string; model?: string }; resolved?: Record<string, { primary?: string | null }> };
        guard?: { mode?: string; calm_ms?: number };
        code?: { enabled?: boolean; provider?: string; model?: string; has_key?: boolean; alive?: boolean; busy?: boolean };
        research?: { depth?: string; model?: string; voice_clip?: boolean };
        stage?: { enabled?: boolean; topmost?: boolean; size?: number; radius?: number };
        hot?: { enabled?: boolean };
        version?: string;
      };
      setRDepth(String(d.research?.depth || "standard"));
      setRModel(String(d.research?.model || ""));
      setStgOn(d.stage?.enabled !== false);
      setStgTop(d.stage?.topmost !== false);
      setStgSize(String(d.stage?.size ?? 760));
      setHotOn(d.hot?.enabled !== false);
      setAppVer(String(d.version || ""));
      setCfgMeta({ vision: d.vision, voice: d.voice, laap: d.laap, proactive: d.proactive, models: d.models });
      setCodeOn(d.code?.enabled !== false);
      setCodeProv(String(d.code?.provider || "deepseek"));
      setCodeModel(String(d.code?.model || "deepseek-flash"));
      setCodeMeta({ has_key: d.code?.has_key, alive: d.code?.alive, busy: d.code?.busy });
      setCodeKey("");
      setBrainBase(d.models?.brain?.base || "");
      setBrainModel(d.models?.brain?.model || "");
      setBrainKey("");
      setGuardMode(String(d.guard?.mode || "standard"));
      setCalmMs(String(d.guard?.calm_ms ?? 300));
      setCapDraft({ ...(d.capabilities || {}) });
      setVoiceEngine(String(d.voice?.engine || "auto"));
      setAsrEngine(String(d.voice?.asr_engine || "auto"));
      setLocalBargeIn(Boolean(d.voice?.local_barge_in));
      setSpecOn(d.voice?.speculation !== false);
      const vd = d.voice as unknown as { realtime_video?: boolean; video?: Record<string, number>; realtime_available?: boolean } | undefined;
      setRtVideo(vd?.realtime_video !== false);
      setRtFps(String(vd?.video?.fps ?? 2));
      setRtWidth(String(vd?.video?.max_width ?? 1024));
      setRtQuality(String(vd?.video?.quality ?? 70));
      setRtOk(vd?.realtime_available !== false);
      const vv = d.voice as unknown as {
        voice_id?: string; style?: string; speed?: number; loudness?: number;
        voices?: Array<{ id: string; name: string; hint: string }>;
        styles?: Array<{ id: string; name: string; hint: string }>;
      } | undefined;
      setVoiceId(String(vv?.voice_id || ""));
      setVoiceStyle(String(vv?.style || "default"));
      setVoiceSpeed(String(vv?.speed ?? 0));
      setVoiceLoud(String(vv?.loudness ?? 0));
      setVoices(vv?.voices || []);
      setStyles(vv?.styles || []);
      setProviders((d as unknown as { providers?: Array<{ name: string; base: string; model: string; apply: string; hint: string }> }).providers || []);
      void loadModels("vision");
      void loadModels("brain");
      void loadModels("code");
      setLaapDraft({ bridge: d.laap?.bridge !== false, skills: d.laap?.skills !== false, prefs: d.laap?.prefs !== false });
      setProDraft({ enabled: d.proactive?.enabled !== false, deep: Boolean(d.proactive?.deep), judge: d.proactive?.judge !== false });
      setVisionBase(d.vision?.base || "");
      setVisionModel(d.vision?.model || "");
      setVisionKey("");
      setVoiceKey("");
    } catch {
      setCfgMsg("控制口不可达（网关没在跑？）");
    }
  }, [controlUrl]);

  const saveSettings = useCallback(async () => {
    setCfgSaving(true);
    setCfgMsg("");
    const patch: Record<string, unknown> = {
      capabilities: capDraft,
      vision: { base: visionBase.trim(), model: visionModel.trim() },
      voice: { engine: voiceEngine, asr_engine: asrEngine, local_barge_in: localBargeIn, speculation: specOn,
               realtime_video: rtVideo, voice_id: voiceId.trim(), style: voiceStyle,
               speed: Math.max(-50, Math.min(100, Number(voiceSpeed) || 0)),
               loudness: Math.max(-50, Math.min(100, Number(voiceLoud) || 0)),
               video: { fps: Math.max(1, Math.min(2, Number(rtFps) || 2)),
                        max_width: Math.max(320, Math.min(1920, Number(rtWidth) || 1024)),
                        quality: Math.max(40, Math.min(90, Number(rtQuality) || 70)) } },
      laap: { ...laapDraft },
      proactive: { ...proDraft },
      models: { brain: { base: brainBase.trim(), model: brainModel.trim() } },
      guard: { mode: guardMode, calm_ms: Math.max(0, Math.min(3000, Number(calmMs) || 0)) },
      code: { enabled: codeOn, provider: codeProv.trim() || "deepseek", model: codeModel.trim() || "deepseek-flash" },
      research: { depth: rDepth, model: rModel.trim(), voice_clip: clipOn },
      stage: { enabled: stgOn, topmost: stgTop, size: Math.max(240, Math.min(1600, Number(stgSize) || 760)) },
      hot: { enabled: hotOn },
    };
    if (codeKey.trim()) (patch.code as Record<string, unknown>).api_key = codeKey.trim();
    if (brainKey.trim()) (patch.models as Record<string, Record<string, string>>).brain.api_key = brainKey.trim();
    if (visionKey.trim()) (patch.vision as Record<string, string>).api_key = visionKey.trim();
    if (voiceKey.trim()) (patch.voice as Record<string, unknown>).api_key = voiceKey.trim();
    if (wsUrl.trim() && wsUrl.trim() !== diveUrl) patch.gateway = { ws_url: wsUrl.trim() };
    try {
      const r = await apiFetch(controlUrl + "/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      const d = (await r.json()) as { ok?: boolean; error?: string; capabilities?: Record<string, boolean>; vision?: { has_key?: boolean }; voice?: { has_key?: boolean; engine?: string; asr_engine?: string; local_barge_in?: boolean; speculation?: boolean; local?: { ok?: boolean; asr_loaded?: boolean; tts_loaded?: boolean; warming?: boolean; sensevoice_ready?: boolean } }; laap?: Record<string, boolean>; proactive?: Record<string, unknown>; code?: { has_key?: boolean; alive?: boolean; busy?: boolean } };
      if (!d.ok) throw new Error(d.error || "保存失败");
      setCapDraft({ ...(d.capabilities || capDraft) });
      setCfgMeta({ vision: d.vision, voice: d.voice, laap: d.laap, proactive: d.proactive });
      if (d.code) setCodeMeta({ has_key: d.code.has_key, alive: d.code.alive, busy: d.code.busy });
      setCodeKey("");
      setVisionKey("");
      setVoiceKey("");
      setBrainKey("");
      try {
        if (diveUrl) window.localStorage.setItem("skc_dive_ws", wsUrl.trim());
      } catch {
        /* ignore */
      }
      setCfgMsg("已保存并生效（语音会话会自动重连）");
      void loadModels("vision", true);
      void loadModels("brain", true);
      void loadModels("code", true);
    } catch (e) {
      setCfgMsg("没保存上：" + (e instanceof Error ? e.message : "控制口不可达"));
    } finally {
      setCfgSaving(false);
    }
  }, [asrEngine, brainBase, brainKey, brainModel, calmMs, capDraft, clipOn, codeKey, codeModel, codeOn, codeProv, controlUrl, diveUrl, guardMode, hotOn, laapDraft, localBargeIn, proDraft, rDepth, rModel, rtFps, rtQuality, rtVideo, rtWidth, specOn, stgOn, stgSize, stgTop, visionBase, visionKey, visionModel, voiceEngine, voiceKey, voiceId, voiceLoud, voiceSpeed, voiceStyle, wsUrl]);

  /* ───────────────── 渲染 ───────────────── */
  const theme = SKYDIVE_CHAT_THEME[state];
  /** 长回答里带公式 / 图 / 标题 / 列表的，走 Md（KaTeX + Mermaid）；短的普通句保持纯文本 */
  const isRich = (t: string) =>
    t.length > 60 && /(^|\n)#{1,4} |\$\$|\\\(|\\\[|```|\*\*[^*\n]+\*\*|\n\s*[-*] |\n\s*\d+[.)] /.test(t);

  const renderText = (m: ChatMessage) => {
    if (m.role === "aris" && isRich(m.text)) return <Md text={m.text} />;
    if (m.role !== "aris" || m.id !== revealId) return m.text;
    return Array.from(m.text).map((ch, i) => (
      <span key={i} className="skc-w" style={{ animationDelay: `${i * 18}ms` }}>
        {ch === " " ? "\u00a0" : ch}
      </span>
    ));
  };

  const lastRole = live ? live.role : messages.length ? messages[messages.length - 1].role : null;
  const stateLabel = useMemo(() => theme.label, [theme.label]);

  return (
    <div
      ref={rootRef}
      onDragOver={(e) => {
        if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
          e.preventDefault();
          if (!dragOver) setDragOver(true);
        }
      }}
      onDragLeave={(e) => {
        if (e.currentTarget === e.target) setDragOver(false);
      }}
      onDrop={(e) => {
        if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
          e.preventDefault();
          setDragOver(false);
          void uploadFile(e.dataTransfer.files[0]);
        }
      }}
      className={`skc-root${fixed ? " skc-fixed" : ""}${className ? ` ${className}` : ""}${dragOver ? " skc-drop" : ""}`}
      data-state={state}
      data-open={open ? "" : undefined}
      data-skc-mic={micOn ? "mic" : "sim"}
      data-skc-mode={wsUrl ? "dive" : "turn"}
      data-skc-surface={windowSurface ? "window" : undefined}
      data-skc-calopen={calOpen ? "" : undefined}
      data-skc-settingsopen={settingsOpen ? "" : undefined}
      style={style}
    >
      {/* 设置开着时把聊天面板收起来：两个面板同宽同位，一齐渲染会让栈高 > 窗口高
          （实测 root 高 918 > 700 → 整个栈顶跑到 -304，设置页标题被顶出窗外） */}
      {open && !settingsOpen && (
        <section className="skc-panel" role="dialog" aria-label="和 Aris 对话">
          <header className="skc-head">
            <div className="skc-who">
              <img className="skc-brand" src="./laap-icon.png" alt="" aria-hidden="true" draggable={false} />
              <span className="skc-title">{title}</span>
              <span className="skc-sub">{subtitle}</span>
            </div>
            <span className="skc-head-tools">
              <button
                type="button"
                className="skc-head-btn"
                data-skc-cal-btn=""
                aria-pressed={calOpen}
                aria-label={calOpen ? "回到对话" : "历史对话日历"}
                title={calOpen ? "回到对话" : "历史对话（按天翻）"}
                onClick={toggleCal}
              >
                {calOpen ? (
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M15 5l-7 7 7 7" />
                  </svg>
                ) : (
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <rect x="3.5" y="5" width="17" height="15.5" rx="2.5" />
                    <path d="M3.5 10h17" />
                    <path d="M8 3.2v3.4M16 3.2v3.4" />
                    <circle cx="8.4" cy="14.2" r="0.9" fill="currentColor" stroke="none" />
                    <circle cx="12" cy="14.2" r="0.9" fill="currentColor" stroke="none" />
                    <circle cx="15.6" cy="14.2" r="0.9" fill="currentColor" stroke="none" />
                  </svg>
                )}
              </button>
              <span className="skc-state" aria-live="polite">
                <i aria-hidden="true" />
                {stateLabel}
              </span>
            </span>
          </header>

          {calOpen ? (
            <div className="skc-cal" data-skc-cal="">
              <header className="skc-cal-head">
                <button type="button" className="skc-cal-nav" onClick={calPrev} aria-label="上个月">
                  ‹
                </button>
                <span className="skc-cal-title">
                  {calY} 年 {calM} 月
                </span>
                <button type="button" className="skc-cal-nav" onClick={calNext} aria-label="下个月">
                  ›
                </button>
                <button
                  type="button"
                  className="skc-cal-today"
                  onClick={() => {
                    setCalY(NOW.getFullYear());
                    setCalM(NOW.getMonth() + 1);
                    void loadDay(todayStr);
                  }}
                >
                  今天
                </button>
              </header>
              <div className="skc-cal-week" aria-hidden="true">
                {["一", "二", "三", "四", "五", "六", "日"].map((w) => (
                  <span key={w}>{w}</span>
                ))}
              </div>
              <div className="skc-cal-grid" role="grid" aria-label="日期">
                {calCells.map((c, i) => {
                  if (!c.d) return <span key={`b${i}`} className="skc-cal-cell" data-blank="" />;
                  const info = calDays[c.ds];
                  const has = !!info && info.count > 0;
                  return (
                    <button
                      type="button"
                      key={c.ds}
                      className="skc-cal-cell"
                      data-has={has ? "" : undefined}
                      data-today={c.ds === todayStr ? "" : undefined}
                      data-sel={c.ds === calSel ? "" : undefined}
                      onClick={() => void loadDay(c.ds)}
                      title={has ? `${info?.count} 条 · ${info?.preview || ""}` : "没有记录"}
                      aria-label={`${c.ds}${has ? `，${info?.count} 条对话` : ""}`}
                    >
                      <span>{c.d}</span>
                      {has && <i aria-hidden="true" />}
                    </button>
                  );
                })}
              </div>
              <div className="skc-cal-sub">
                <span>
                  {calSel || "选一天"} · {calBusy ? "加载中…" : `${calItems.length} 条`}
                </span>
                {calErr && <span className="skc-cal-err">{calErr}</span>}
              </div>
              <div className="skc-cal-list" data-skc-cal-list="">
                {!calBusy && calItems.length === 0 && (
                  <p className="skc-cal-empty">{calSel ? "这天没有留下对话。" : "点一个有圆点的日子，看那天的对话。"}</p>
                )}
                {calItems.map((it) => (
                  <button
                    type="button"
                    key={it.id}
                    className="skc-cal-item"
                    data-role={it.role === "user" ? "you" : "aris"}
                    data-open={calExpanded === it.id ? "" : undefined}
                    onClick={() => setCalExpanded((cur) => (cur === it.id ? "" : it.id))}
                  >
                    <span className="skc-cal-meta">
                      <em>{it.time || ""}</em>
                      <b>{SOURCE_LABEL[it.source || ""] || it.source || ""}</b>
                      <i>{it.role === "user" ? "lorry" : "Aris"}</i>
                    </span>
                    <span className="skc-cal-text">{it.text}</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="skc-stream" ref={streamRef} aria-live="polite">
              {messages.map((m) => {
                const doc = m.doc;
                const media = m.media;
                return (
                  <div key={m.id} className="skc-msg" data-role={m.role} data-last={m.id === messages[messages.length - 1].id ? "" : undefined}>
                    {doc ? (
                      <span className="skc-bubble skc-doc">
                        <b className="skc-doc-title">{doc.title}</b>
                        <span className="skc-doc-meta">
                          {doc.words ? `${doc.words} 字` : ""}
                          {typeof doc.score === "number" ? ` · 审稿 ${doc.score}/10` : ""}
                        </span>
                        {doc.verdict && <span className="skc-doc-verdict">{doc.verdict}</span>}
                        <span className="skc-doc-body" data-open={docOpen[m.id] ? "" : undefined}>
                          <Md text={docOpen[m.id] ? doc.text : doc.text.split("\n").slice(0, 10).join("\n")} />
                        </span>
                        <button
                          type="button"
                          className="skc-doc-btn"
                          onClick={() => setDocOpen((cur) => ({ ...cur, [m.id]: !cur[m.id] }))}
                        >
                          {docOpen[m.id] ? "收起" : "展开全文"}
                        </button>
                      </span>
                    ) : (
                      <span className="skc-bubble">{renderText(m)}</span>
                    )}
                    {m.tag === "proactive" && <span className="skc-tagchip">主动</span>}
                    {m.tag === "research" && !doc && <span className="skc-tagchip">研究</span>}
                    {media && (
                      <span className="skc-media" data-kind={media.kind}>
                        {media.kind === "video" ? (
                          <video src={mediaUrl(media.path)} controls playsInline />
                        ) : media.kind === "audio" ? (
                          <audio src={mediaUrl(media.path)} controls />
                        ) : (
                          <img
                            src={mediaUrl(media.path)}
                            alt="图片"
                            role="button"
                            tabIndex={0}
                            title="点一下放到屏幕上"
                            onClick={() => void stagePath(media.path, "image")}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") void stagePath(media.path, "image");
                            }}
                          />
                        )}
                        <button type="button" className="skc-media-btn" onClick={() => void stagePath(media.path, media.kind)}>
                          放屏幕上
                        </button>
                      </span>
                    )}
                  </div>
                );
              })}
              {live && (
                <div className="skc-msg skc-msg-live" data-role={live.role} data-live="">
                  <span className="skc-bubble">{live.text}</span>
                </div>
              )}
              {state === "thinking" && (
                <div className="skc-msg skc-msg-think" data-role="aris">
                  <span className="skc-bubble skc-think">
                    <i />
                    <i />
                    <i />
                    <em>{THINK_WORDS[thinkingWord]}</em>
                  </span>
                </div>
              )}
            </div>
          )}

          <div className="skc-tools">
            <button
              type="button"
              className="skc-chipbtn"
              data-on={researchOn ? "" : undefined}
              aria-pressed={researchOn}
              title="探索研究模式：立题→取证→分节写作→审稿→修订"
              onClick={() => setResearchOn((v) => !v)}
            >
              深研
            </button>
            <button
              type="button"
              className="skc-chipbtn"
              data-on={clipOn ? "" : undefined}
              aria-pressed={clipOn}
              title="回复附一段语音录音（wav）"
              onClick={() =>
                setClipOn((v) => {
                  const n = !v;
                  try {
                    window.localStorage.setItem("skc_clip", n ? "1" : "0");
                  } catch {
                    /* ignore */
                  }
                  return n;
                })
              }
            >
              录音
            </button>
            <button type="button" className="skc-chipbtn" disabled={upBusy} title="发图片 / 录音 / 视频" onClick={() => fileRef.current?.click()}>
              {upBusy ? "上传中…" : "发文件"}
            </button>
            <input
              ref={fileRef}
              type="file"
              className="skc-file"
              accept="image/*,video/*,audio/*"
              onChange={(e) => {
                const f = e.target.files && e.target.files[0];
                if (f) void uploadFile(f);
                e.currentTarget.value = "";
              }}
            />
            <span className="skc-tools-hint">
              {researchOn ? "研究模式：立题→取证→写作→审稿→成稿" : clipOn ? "回复会附一段语音录音" : ""}
            </span>
          </div>

          <form className="skc-form" onSubmit={onSubmit} autoComplete="off">
            <input
              ref={inputRef}
              className="skc-field"
              type="text"
              value={value}
              maxLength={400}
              placeholder={researchOn ? "抛一个问题，我去查证、写成研究稿…" : "说点什么…"}
              aria-label="输入消息"
              spellCheck={false}
              onChange={(e) => setValue(e.target.value)}
            />
            <button className="skc-send" type="submit" disabled={!value.trim()} aria-label="发送">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M12 19V5" />
                <path d="M5.5 11.5L12 5l6.5 6.5" />
              </svg>
            </button>
          </form>

          <footer className="skc-foot">
            <span className="skc-mic" data-on={micOn ? "" : undefined}>
              <span className="skc-bars" aria-hidden="true">
                <i />
                <i />
                <i />
                <i />
                <i />
              </span>
              {micOn ? (wsUrl ? "全双工 · 直接说话，随时能打断" : "麦克风已开 · 我能听见你的声音") : "麦克风没开（画面用电平模拟）"}
            </span>
          </footer>
        </section>
      )}

      {settingsOpen && (
        <section className="skc-settings" role="dialog" aria-label="LAAP-dive 设置" data-skc-settings="">
          <header className="skc-set-head">
            <span className="skc-set-title">LAAP-dive 设置</span>
            <button type="button" className="skc-set-x" onClick={() => setSettingsOpen(false)} aria-label="关闭设置">
              ×
            </button>
          </header>
          <img className="skc-set-logo" src="./laap-logo-clean.png" alt="LAAP" draggable={false} />
          <div className="skc-set-body">
            <label className="skc-set-row">
              <span>网关地址</span>
              <input
                className="skc-set-in"
                data-set="ws"
                value={wsUrl}
                onChange={(e) => setWsUrl(e.target.value)}
                spellCheck={false}
              />
            </label>
            <div className="skc-set-sub">能力开关</div>
            <div className="skc-caps" role="group" aria-label="能力开关">
              {CAP_ITEMS.map((c) => {
                const on = capDraft[c.key] !== false;
                return (
                  <button
                    key={c.key}
                    type="button"
                    role="switch"
                    aria-checked={on}
                    className="skc-cap"
                    data-cap={c.key}
                    data-on={on ? "" : undefined}
                    title={c.hint}
                    onClick={() => setCapDraft((p) => ({ ...p, [c.key]: !(p[c.key] !== false) }))}
                  >
                    <i aria-hidden="true" />
                    <span>{c.label}</span>
                  </button>
                );
              })}
            </div>
            <div className="skc-set-sub">音效</div>
            <div className="skc-seg" role="radiogroup" aria-label="音效" data-seg="sfx">
              {[
                { k: true, label: "开" },
                { k: false, label: "关" },
              ].map((o) => (
                <button
                  key={String(o.k)}
                  type="button"
                  role="radio"
                  aria-checked={sfxOn === o.k}
                  className="skc-segbtn"
                  data-sfx={o.k ? "on" : "off"}
                  data-on={sfxOn === o.k ? "" : undefined}
                  onClick={() => {
                    setSfxOn(o.k);
                    try {
                      window.localStorage.setItem("skc_sfx", o.k ? "1" : "0");
                    } catch {
                      /* ignore */
                    }
                    if (o.k) playSfx("tap");
                  }}
                >
                  {o.label}
                </button>
              ))}
            </div>
            <div className="skc-set-sub">语音风格</div>
            <div className="skc-chips" role="radiogroup" aria-label="说话风格">
              {(styles.length ? styles : [{ id: "default", name: "默认", hint: "自然、短" }]).map((s) => (
                <button
                  key={s.id}
                  type="button"
                  role="radio"
                  aria-checked={voiceStyle === s.id}
                  className="skc-chip"
                  data-on={voiceStyle === s.id ? "" : undefined}
                  title={s.hint}
                  onClick={() => setVoiceStyle(s.id)}
                >
                  {s.name}
                </button>
              ))}
            </div>
            <div className="skc-chips" role="radiogroup" aria-label="音色">
              {(voices.length ? voices : [{ id: "", name: "小何 3.0（内置）", hint: "台湾腔女声" }]).map((v) => (
                <button
                  key={v.id || "default"}
                  type="button"
                  role="radio"
                  aria-checked={voiceId === v.id}
                  className="skc-chip"
                  data-on={voiceId === v.id ? "" : undefined}
                  title={v.hint}
                  onClick={() => setVoiceId(v.id)}
                >
                  {v.name}
                </button>
              ))}
            </div>
            <label className="skc-set-row">
              <span>音色 ID</span>
              <input className="skc-set-in" data-set="voice-id" value={voiceId} placeholder="留空 = 小何 3.0（也可粘官方音色名）" onChange={(e) => setVoiceId(e.target.value)} spellCheck={false} />
            </label>
            <label className="skc-set-row">
              <span>语速</span>
              <input className="skc-set-in skc-range" data-set="voice-speed" type="range" min={-50} max={100} step={5} value={voiceSpeed} onChange={(e) => setVoiceSpeed(e.target.value)} />
            </label>
            <label className="skc-set-row">
              <span>音量</span>
              <input className="skc-set-in skc-range" data-set="voice-loud" type="range" min={-50} max={100} step={5} value={voiceLoud} onChange={(e) => setVoiceLoud(e.target.value)} />
            </label>
            <div className="skc-set-sub">语音引擎</div>
            <div className="skc-seg" role="radiogroup" aria-label="语音引擎" data-seg="voice-engine">
              {[
                { k: "auto", label: "自动", hint: "云端 Seeduplex 优先，连不上自动转本机语音" },
                { k: "cloud", label: "云端", hint: "只用 Seeduplex 全双工（靠外网 + 额度）" },
                { k: "local", label: "本地", hint: "只用本机语音（faster-whisper + Qwen3-TTS，:8762），不花云端额度" },
              ].map((o) => (
                <button
                  key={o.k}
                  type="button"
                  role="radio"
                  aria-checked={voiceEngine === o.k}
                  className="skc-segbtn"
                  data-eng={o.k}
                  data-on={voiceEngine === o.k ? "" : undefined}
                  title={o.hint}
                  onClick={() => setVoiceEngine(o.k)}
                >
                  {o.label}
                </button>
              ))}
            </div>
            <div className="skc-set-sub">实时视频（Seed-Realtime · 带眼睛）</div>
            <div className="skc-set-hint" data-rt={rtOk ? "ok" : "blocked"}>
              {rtOk
                ? "屏幕帧（≤2fps，画面变了才发）进同一条语音会话；眼睛就在模型里"
                : "未开通 / 被拒（45000030）：现在自动退回纯语音 Seeduplex；用上面「语音 Key」自己的 key 去豆包控制台开通「端到端实时音视频通话」后即生效"}
            </div>
            <div className="skc-seg" role="radiogroup" aria-label="实时视频开关" data-seg="rt-video">
              {[{ k: true, label: "开" }, { k: false, label: "关" }].map((o) => (
                <button
                  key={String(o.k)}
                  type="button"
                  role="radio"
                  aria-checked={rtVideo === o.k}
                  className="skc-segbtn"
                  data-rt-video={o.k ? "1" : "0"}
                  data-on={rtVideo === o.k ? "" : undefined}
                  onClick={() => setRtVideo(o.k)}
                >
                  {o.label}
                </button>
              ))}
            </div>
            <label className="skc-set-row">
              <span>帧率（≤ 2）</span>
              <input className="skc-set-in" data-set="rt-fps" value={rtFps} onChange={(e) => setRtFps(e.target.value)} spellCheck={false} />
            </label>
            <label className="skc-set-row">
              <span>最大宽 px</span>
              <input className="skc-set-in" data-set="rt-width" value={rtWidth} onChange={(e) => setRtWidth(e.target.value)} spellCheck={false} />
            </label>
            <label className="skc-set-row">
              <span>JPEG 质量</span>
              <input className="skc-set-in" data-set="rt-quality" value={rtQuality} onChange={(e) => setRtQuality(e.target.value)} spellCheck={false} />
            </label>
            <div className="skc-set-sub">转写引擎</div>
            <div className="skc-seg" role="radiogroup" aria-label="转写引擎" data-seg="asr-engine">
              {[
                { k: "auto", label: "自动", hint: "有 SenseVoice 模型就用它，没有就回本机 :8762" },
                { k: "sensevoice", label: "SenseVoice", hint: "只用进程内 SenseVoice（sherpa-onnx，不用 :8762）；模型不在就转写不了" },
                { k: "server", label: "本机服务", hint: "只用 :8762 的 faster-whisper" },
              ].map((o) => (
                <button
                  key={o.k}
                  type="button"
                  role="radio"
                  aria-checked={asrEngine === o.k}
                  className="skc-segbtn"
                  data-asr={o.k}
                  data-on={asrEngine === o.k ? "" : undefined}
                  title={o.hint}
                  onClick={() => setAsrEngine(o.k)}
                >
                  {o.label}
                </button>
              ))}
            </div>
            <div className="skc-set-hint" data-sensevoice={cfgMeta?.voice?.local?.sensevoice_ready ? "ok" : "off"}>
              {cfgMeta?.voice?.local?.sensevoice_ready
                ? "SenseVoice 模型已就位（本机进程内转写）"
                : "SenseVoice 模型未安装 —— 自动模式下走 :8762 的 faster-whisper"}
            </div>
            <div className="skc-set-hint" data-local-voice={cfgMeta?.voice?.local?.ok ? "ok" : "off"}>
              {cfgMeta?.voice?.local?.ok
                ? cfgMeta.voice.local.warming
                  ? "本机语音预热中（端口已开 · 模型后台加载，说第一句会在加载锁上等，不用重启）"
                  : `本机语音在线（ASR${cfgMeta.voice.local.asr_loaded ? "✓" : "✗"} · TTS${cfgMeta.voice.local.tts_loaded ? "✓" : "✗"}）`
                : "本机语音服务不在（127.0.0.1:8762）—— 本地兑底用不了"}
            </div>
            <div className="skc-set-sub">麦克风</div>
            <label className="skc-set-row">
              <span>输入设备</span>
              <select
                className="skc-set-in"
                data-set="mic"
                aria-label="麦克风"
                value={micPick}
                onChange={(e) => {
                  const v = e.target.value;
                  setMicPick(v);
                  try {
                    if (v) window.localStorage.setItem("skc_mic_id", v);
                    else window.localStorage.removeItem("skc_mic_id");
                  } catch { /* ignore */ }
                  setMicRev((n) => n + 1);
                }}
              >
                <option value="">自动（优先真麦克风）</option>
                {micDevices.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.label}
                    {isVirtualMicLabel(d.label) ? " · 虚拟" : ""}
                  </option>
                ))}
              </select>
            </label>
            <div className="skc-set-hint" data-mic-name={micName || ""} data-mic-virtual={micName && isVirtualMicLabel(micName) ? "1" : "0"}>
              {micName
                ? `在用：${micName}${isVirtualMicLabel(micName) ? "（这是虚拟声卡，没声音——换一只真麦克风）" : ""}`
                : "还没取到麦克风"}
            </div>
            <div className="skc-caps" role="group" aria-label="本地语音打断">
              <button
                type="button"
                role="switch"
                aria-checked={localBargeIn}
                className="skc-cap"
                data-sw="local-barge-in"
                data-on={localBargeIn ? "" : undefined}
                title="本地语音时你开口就能打断我。没回声消除，开扬声器会自打断——建议戴耳机再开"
                onClick={() => setLocalBargeIn((v) => !v)}
              >
                <i aria-hidden="true" />
                <span>本地语音可打断（戴耳机）</span>
              </button>
              <button
                type="button"
                role="switch"
                aria-checked={specOn}
                className="skc-cap"
                data-sw="voice-speculation"
                data-on={specOn ? "" : undefined}
                title="推测门：半句静音时就把转写+回答先算着，真说完了才放；你又开口了就扔掉"
                onClick={() => setSpecOn((v) => !v)}
              >
                <i aria-hidden="true" />
                <span>推测门（先说半句就开算）</span>
              </button>
            </div>
            <div className="skc-set-sub">主动观察</div>
            <div className="skc-caps" role="group" aria-label="主动观察开关">
              {([
                { k: "enabled", label: "主动观察", hint: "看着屏幕，该说话时说一句" },
                { k: "deep", label: "语义看屏", hint: "用多模态看一眼屏幕语义（慢一点、有成本）" },
                { k: "judge", label: "该不该说判官", hint: "规则想说时先问一句「这场合合适吗」" },
              ] as const).map((c) => {
                const on = proDraft[c.k];
                return (
                  <button
                    key={c.k}
                    type="button"
                    role="switch"
                    aria-checked={on}
                    className="skc-cap"
                    data-sw={`proactive-${c.k}`}
                    data-on={on ? "" : undefined}
                    title={c.hint}
                    onClick={() => setProDraft((p) => ({ ...p, [c.k]: !p[c.k] }))}
                  >
                    <i aria-hidden="true" />
                    <span>{c.label}</span>
                  </button>
                );
              })}
            </div>
            <div className="skc-set-sub">LAAP 打通</div>
            <div className="skc-caps" role="group" aria-label="LAAP 打通开关">
              {([
                { k: "bridge", label: "LAAP 工具桥", hint: "laap_tool_search / laap_tool_call（relay :8091）" },
                { k: "skills", label: "技能库", hint: "skill_route / skill_read（:11528）" },
                { k: "prefs", label: "偏好积累", hint: "从对话里提炼 lorry 的长期偏好，写进记忆" },
              ] as const).map((c) => {
                const on = laapDraft[c.k];
                return (
                  <button
                    key={c.k}
                    type="button"
                    role="switch"
                    aria-checked={on}
                    className="skc-cap"
                    data-sw={`laap-${c.k}`}
                    data-on={on ? "" : undefined}
                    title={c.hint}
                    onClick={() => setLaapDraft((p) => ({ ...p, [c.k]: !p[c.k] }))}
                  >
                    <i aria-hidden="true" />
                    <span>{c.label}</span>
                  </button>
                );
              })}
            </div>
            <label className="skc-set-row">
              <span>语音 Key</span>
              <input
                className="skc-set-in"
                data-set="vokey"
                type="password"
                value={voiceKey}
                placeholder={cfgMeta?.voice?.has_key ? "已保存（留空不改）" : "填自己的火山语音 API Key"}
                onChange={(e) => setVoiceKey(e.target.value)}
                spellCheck={false}
              />
            </label>
            <div className="skc-set-hint" data-volc-key="">
              <button
                type="button"
                className="skc-link"
                onClick={() => openExt("https://console.volcengine.com/speech/new/setting/apikeys?projectName=default")}
              >
                去火山控制台申请自己的 Key ↗
              </button>
              　语音（Seeduplex）和视频流（Seed-Realtime）共用这一个 Key，每一台填自己的。
            </div>
            <div className="skc-set-sub">视觉模型</div>
            <div className="skc-chips" role="group" aria-label="多模态模型渠道">
              {providers.map((p) => (
                <span key={p.name} className="skc-prov">
                  <button
                    type="button"
                    className="skc-chip"
                    data-on={visionBase === p.base && visionModel === p.model ? "" : undefined}
                    title={p.hint}
                    onClick={() => {
                      setVisionBase(p.base);
                      setVisionModel(p.model);
                    }}
                  >
                    {p.name}
                  </button>
                  <button type="button" className="skc-link" onClick={() => openExt(p.apply)} title={`用浏览器打开 ${p.name} 申请页`}>
                    去申请 ↗
                  </button>
                </span>
              ))}
            </div>
            <label className="skc-set-row">
              <span>API 地址</span>
              <input className="skc-set-in" data-set="vbase" value={visionBase} onChange={(e) => setVisionBase(e.target.value)} spellCheck={false} />
            </label>
            <label className="skc-set-row">
              <span>模型</span>
              <select className="skc-set-in skc-sel" data-set="vmodel" value={visionModel} onChange={(e) => setVisionModel(e.target.value)}>
                {Array.from(new Set([visionModel, ...(modelOpts.vision || [])].filter(Boolean))).map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </label>
            <label className="skc-set-row">
              <span>API Key</span>
              <input
                className="skc-set-in"
                data-set="vkey"
                type="password"
                value={visionKey}
                placeholder={cfgMeta?.vision?.has_key ? "已保存（留空不改）" : "填 key"}
                onChange={(e) => setVisionKey(e.target.value)}
                spellCheck={false}
              />
            </label>
            <div className="skc-set-sub">主脑模型（Qwen4）</div>
            <div className="skc-set-hint" data-brain-resolved={cfgMeta?.models?.resolved?.brain?.primary || ""}>
              {cfgMeta?.models?.resolved?.brain?.primary
                ? `现在用：${cfgMeta.models.resolved.brain.primary}`
                : "留空就走内置路线：本机 qwen4:35b-a3b → 云端备胎"}
            </div>
            <label className="skc-set-row">
              <span>API 地址</span>
              <input className="skc-set-in" data-set="bbase" value={brainBase} placeholder="http://127.0.0.1:11434/v1（留空=内置）" onChange={(e) => setBrainBase(e.target.value)} spellCheck={false} />
            </label>
            <label className="skc-set-row">
              <span>模型</span>
              <select className="skc-set-in skc-sel" data-set="bmodel" value={brainModel} onChange={(e) => setBrainModel(e.target.value)}>
                <option value="">（留空=内置 qwen4:35b-a3b）</option>
                {Array.from(new Set([brainModel, ...(modelOpts.brain || [])].filter(Boolean))).map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </label>
            <label className="skc-set-row">
              <span>API Key</span>
              <input className="skc-set-in" data-set="bkey" type="password" value={brainKey} placeholder="本地不用填" onChange={(e) => setBrainKey(e.target.value)} spellCheck={false} />
            </label>
            <div className="skc-set-sub">安全门</div>
            <div className="skc-seg" role="radiogroup" aria-label="执行模式" data-seg="guard-mode">
              {[
                { k: "standard", label: "标准", hint: "只拦危险动作（硬拒）、风险词先问、重复动作防抖" },
                { k: "confirm_all", label: "都要确认", hint: "所有会改东西的动作都先问一句" },
                { k: "dry_run", label: "演练", hint: "只说不做，任何动手都拦下" },
              ].map((o) => (
                <button
                  key={o.k}
                  type="button"
                  role="radio"
                  aria-checked={guardMode === o.k}
                  className="skc-segbtn"
                  data-guard={o.k}
                  data-on={guardMode === o.k ? "" : undefined}
                  title={o.hint}
                  onClick={() => setGuardMode(o.k)}
                >
                  {o.label}
                </button>
              ))}
            </div>
            <label className="skc-set-row">
              <span>动手前静一静 ms</span>
              <input className="skc-set-in" data-set="calm" value={calmMs} onChange={(e) => setCalmMs(e.target.value)} spellCheck={false} />
            </label>
            <div className="skc-set-sub">代码引擎（PI）</div>
            <div className="skc-set-hint" data-code-state={codeMeta.alive ? (codeMeta.busy ? "busy" : "idle") : "off"}>
              {codeMeta.alive ? (codeMeta.busy ? "已预热 · 正在写" : "已预热 · 空闲") : "未起（第一句会稍慢）"}
              {codeMeta.has_key === false ? " · 还缺 API Key" : ""}
            </div>
            <div className="skc-seg" role="radiogroup" aria-label="代码引擎开关" data-seg="code-on">
              {[{ k: true, label: "开" }, { k: false, label: "关" }].map((o) => (
                <button
                  key={String(o.k)}
                  type="button"
                  role="radio"
                  aria-checked={codeOn === o.k}
                  className="skc-segbtn"
                  data-code-on={o.k ? "1" : "0"}
                  data-on={codeOn === o.k ? "" : undefined}
                  onClick={() => setCodeOn(o.k)}
                >
                  {o.label}
                </button>
              ))}
            </div>
            <label className="skc-set-row">
              <span>提供方</span>
              <input className="skc-set-in" data-set="code-prov" value={codeProv} placeholder="deepseek" onChange={(e) => setCodeProv(e.target.value)} spellCheck={false} />
            </label>
            <label className="skc-set-row">
              <span>模型</span>
              <select className="skc-set-in skc-sel" data-set="code-model" value={codeModel} onChange={(e) => setCodeModel(e.target.value)}>
                {Array.from(new Set([codeModel, ...(modelOpts.code || [])].filter(Boolean))).map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </label>
            <label className="skc-set-row">
              <span>API Key</span>
              <input className="skc-set-in" data-set="code-key" type="password" value={codeKey} placeholder={codeMeta.has_key ? "已保存（不改就留空）" : "不填就用视觉那份 deepseek key"} onChange={(e) => setCodeKey(e.target.value)} spellCheck={false} />
            </label>
            <div className="skc-set-sub">探索研究模式</div>
            <div className="skc-seg" role="radiogroup" aria-label="研究深度" data-seg="research-depth">
              {[
                { k: "quick", label: "快研" },
                { k: "standard", label: "标准" },
                { k: "deep", label: "深研" },
              ].map((o) => (
                <button
                  key={o.k}
                  type="button"
                  role="radio"
                  aria-checked={rDepth === o.k}
                  className="skc-segbtn"
                  data-r-depth={o.k}
                  data-on={rDepth === o.k ? "" : undefined}
                  onClick={() => setRDepth(o.k)}
                >
                  {o.label}
                </button>
              ))}
            </div>
            <label className="skc-set-row">
              <span>研究模型</span>
              <select className="skc-set-in skc-sel" data-set="r-model" value={rModel} onChange={(e) => setRModel(e.target.value)}>
                <option value="">跟随主脑（默认）</option>
                {Array.from(new Set([rModel, ...(modelOpts.brain || [])].filter(Boolean))).map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </label>
            <div className="skc-set-sub">无边框舞台（屏幕上直接放图 / 视频 / 录音）</div>
            <div className="skc-seg" role="radiogroup" aria-label="舞台上屏开关" data-seg="stage-on">
              {[
                { k: true, label: "开" },
                { k: false, label: "关" },
              ].map((o) => (
                <button
                  key={String(o.k)}
                  type="button"
                  role="radio"
                  aria-checked={stgOn === o.k}
                  className="skc-segbtn"
                  data-stage-on={o.k ? "1" : "0"}
                  data-on={stgOn === o.k ? "" : undefined}
                  onClick={() => setStgOn(o.k)}
                >
                  {o.label}
                </button>
              ))}
            </div>
            <div className="skc-seg" role="radiogroup" aria-label="舞台是否置顶" data-seg="stage-top">
              {[
                { k: true, label: "置顶" },
                { k: false, label: "不置顶" },
              ].map((o) => (
                <button
                  key={String(o.k)}
                  type="button"
                  role="radio"
                  aria-checked={stgTop === o.k}
                  className="skc-segbtn"
                  data-stage-top={o.k ? "1" : "0"}
                  data-on={stgTop === o.k ? "" : undefined}
                  onClick={() => setStgTop(o.k)}
                >
                  {o.label}
                </button>
              ))}
            </div>
            <label className="skc-set-row">
              <span>舞台长边 px</span>
              <input
                className="skc-set-in"
                data-set="stage-size"
                value={stgSize}
                onChange={(e) => setStgSize(e.target.value)}
                spellCheck={false}
              />
            </label>
            <div className="skc-set-sub">热加载（改代码 / 前端资源后自动生效，不用手动重启）</div>
            <div className="skc-seg" role="radiogroup" aria-label="热加载开关" data-seg="hot-on">
              {[
                { k: true, label: "开" },
                { k: false, label: "关" },
              ].map((o) => (
                <button
                  key={String(o.k)}
                  type="button"
                  role="radio"
                  aria-checked={hotOn === o.k}
                  className="skc-segbtn"
                  data-hot-on={o.k ? "1" : "0"}
                  data-on={hotOn === o.k ? "" : undefined}
                  onClick={() => setHotOn(o.k)}
                >
                  {o.label}
                </button>
              ))}
            </div>
          </div>
          <footer className="skc-set-foot">
            <button type="button" className="skc-set-save" onClick={() => void saveSettings()} disabled={cfgSaving}>
              {cfgSaving ? "保存中…" : "保存并应用"}
            </button>
            {windowSurface && (
              <button
                type="button"
                className="skc-set-quit"
                data-set="quit"
                title="关掉悬浮球和语音网关"
                onClick={() => pwApi()?.quit?.()}
              >
                退出
              </button>
            )}
            <span className="skc-set-msg" aria-live="polite">
              {cfgMsg}
            </span>
            {appVer && (
              <span className="skc-ver" title="LAAP-dive 版本">
                v{appVer}
              </span>
            )}
          </footer>
        </section>
      )}

      <button
        type="button"
        className="skc-orb"
        onClick={(e) => {
          if (dragSuppressClick.current) {
            dragSuppressClick.current = false;
            e.preventDefault();
            return;
          }
          toggle();
          sfx(open ? "close" : "open");
        }}
        onContextMenu={(e) => {
          e.preventDefault();
          sfx("tap");
          void openSettings();
        }}
        onPointerDown={(e) => {
          if (!pwApi()?.drag_move) return;
          dragRef.current = { x: e.screenX, y: e.screenY, moved: false };
          // 抓住指针：拖快时鼠标会瞬间跑到球外面，不 capture 就收不到 pointermove，
          // 表现为「扯一下跟不上鼠标、一跳一跳」。
          try {
            e.currentTarget.setPointerCapture(e.pointerId);
          } catch {
            /* 老内核没有 */
          }
        }}
        onPointerMove={(e) => {
          const d = dragRef.current;
          if (!d) return;
          const dx = e.screenX - d.x;
          const dy = e.screenY - d.y;
          if (!dx && !dy) return;
          d.x = e.screenX;
          d.y = e.screenY;
          if (Math.abs(dx) + Math.abs(dy) > 2) d.moved = true;
          pwApi()?.drag_move?.(dx, dy);
        }}
        onPointerUp={() => {
          const d = dragRef.current;
          dragRef.current = null;
          if (d?.moved) {
            dragSuppressClick.current = true;
            pwApi()?.drag_end?.();
          }
        }}
        onPointerCancel={() => {
          dragRef.current = null;
        }}
        aria-label={open ? "收起对话" : "和 Aris 说话"}
        aria-expanded={open}
        title={lastRole === "aris" ? "Aris（右键设置）" : "LAAP-dive（右键设置）"}
      >
        <span className="skc-bed" aria-hidden="true" />
        <span className="skc-halo" aria-hidden="true" />
        <canvas className="skc-canvas" ref={canvasRef} aria-hidden="true" />
        <span className="skc-tag" aria-hidden="true">
          {theme.label}
        </span>
      </button>
    </div>
  );
}
