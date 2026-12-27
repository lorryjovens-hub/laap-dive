/**
 * LAAP-dive 的音频管线（AudioWorklet）：采集与播放都离开主线程。
 *
 * 为什么换掉原来的 ScriptProcessor + AudioBufferSourceNode 排队（「说话卡顿」的根）：
 *  · 原播放：每来一块 24k PCM → 新建一个 AudioBufferSourceNode → 接在 head 后面。
 *    调度全在主线程；主线程一忙（React 重渲染、点云球 rAF）或者块到得晚，就会在
 *    head < now+0.02 时把 head 重置 —— 听感就是「一句一顿」。
 *  · 原采集：ScriptProcessor（主线程回调）+ setInterval(20ms) 补发，一样看主线程脸色。
 *
 * 现在：
 *  · dive-player 在音频线程里维护 Float32 队列，带 80ms 预缓冲；空转会打点
 *    （underrun 计数）—— 卡不卡顿从此是可以量出来的数，而不是感觉。
 *  · dive-capture 在音频线程里把输入攒成 20ms / 320 样本的 Int16 块直接推出来，
 *    主线程拿到就 ws.send，不再有定时器。
 *
 * 降级：浏览器没有 AudioWorklet（极少见）时 create* 返回 null，调用方回落到旧办法。
 */

const WORKLET_SRC = `
class DivePlayer extends AudioWorkletProcessor {
  constructor() {
    super();
    this.q = [];          // Float32Array 队列
    this.off = 0;         // 队首块已读偏移
    this.queued = 0;      // 已排队样本数
    this.playing = false;
    this.underruns = 0;
    this.basePre = Math.round(sampleRate * 0.08);   // 80ms 预缓冲
    this.pre = this.basePre;                       // 自适应预缓冲：断粮就长（抗抖动），稳定久了就缩（降延迟）
    this.good = 0;
    this.port.onmessage = (e) => {
      const d = e.data;
      if (!d) return;
      if (d.type === 'push') { this.q.push(d.samples); this.queued += d.samples.length; }
      else if (d.type === 'flush') { this.q = []; this.off = 0; this.queued = 0; this.playing = false; this.pre = this.basePre; this.good = 0; this.port.postMessage({ type: 'flushed' }); }
      else if (d.type === 'stats') this.port.postMessage({ type: 'stats', queued: this.queued, underruns: this.underruns, playing: this.playing, preMs: Math.round((this.pre / sampleRate) * 1000) });
    };
  }
  process(inputs, outputs) {
    const out = outputs[0] && outputs[0][0];
    if (!out) return true;
    if (!this.playing) {
      if (this.queued >= this.pre) this.playing = true;
      else return true;              // 输出缓冲默认是 0（静音）
    }
    let i = 0;
    while (i < out.length) {
      const cur = this.q[0];
      if (!cur) break;
      const take = Math.min(out.length - i, cur.length - this.off);
      out.set(cur.subarray(this.off, this.off + take), i);
      i += take; this.off += take; this.queued -= take;
      if (this.off >= cur.length) { this.q.shift(); this.off = 0; }
    }
    if (i < out.length) {
      // 断粮：这一块剩下的部分只能是静音；记一笔，然后回预缓冲状态等下一段
      this.underruns += 1;
      this.pre = Math.min(Math.round(sampleRate * 0.5), Math.round(this.pre * 1.6));   // 抗抖动：Buffer 长一点
      this.good = 0;
      this.port.postMessage({ type: 'underrun', ms: Math.round(((out.length - i) / sampleRate) * 1000), preMs: Math.round((this.pre / sampleRate) * 1000) });
      this.playing = false;
    } else {
      // 这一块吐满了：连续稳定 20 次（≈几百 ms）才缓慢收回预缓冲，避免来回振荡
      this.good += 1;
      if (this.good >= 20) { this.good = 0; if (this.pre > this.basePre) this.pre = Math.max(this.basePre, Math.round(this.pre * 0.92)); }
    }
    return true;
  }
}
registerProcessor('dive-player', DivePlayer);

class DiveCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buf = new Int16Array(320);   // 16k 下 20ms
    this.n = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      let x = ch[i];
      if (x > 1) x = 1; else if (x < -1) x = -1;
      this.buf[this.n++] = x < 0 ? x * 32768 : x * 32767;
      if (this.n >= 320) {
        const out = this.buf.slice();          // 新 ArrayBuffer
        this.port.postMessage(out.buffer, [out.buffer]);
        this.n = 0;
      }
    }
    return true;
  }
}
registerProcessor('dive-capture', DiveCapture);
`;

let moduleUrl: string | null = null;
const loaded = new WeakSet<BaseAudioContext>();

async function ensureWorklet(ctx: BaseAudioContext): Promise<boolean> {
  if (!ctx.audioWorklet) return false;
  if (loaded.has(ctx)) return true;
  if (!moduleUrl) moduleUrl = URL.createObjectURL(new Blob([WORKLET_SRC], { type: "application/javascript" }));
  try {
    await ctx.audioWorklet.addModule(moduleUrl);
    loaded.add(ctx);
    return true;
  } catch (e) {
    console.warn("[laap-dive] AudioWorklet 加载失败:", e);
    return false;
  }
}

export interface DivePlayer {
  node: AudioWorkletNode;
  /** 推一块 24k 单声道 Float32（会转移 buffer） */
  push(samples: Float32Array): void;
  /** 立刻清空（打断 / 断线重连） */
  flush(): void;
  /** 累计断粮次数 */
  underruns(): number;
  dest(): AudioDestinationNode;
}

export async function createDivePlayer(ctx: AudioContext): Promise<DivePlayer | null> {
  if (!(await ensureWorklet(ctx))) return null;
  const node = new AudioWorkletNode(ctx, "dive-player", {
    numberOfInputs: 0,
    numberOfOutputs: 1,
    outputChannelCount: [1],
  });
  node.connect(ctx.destination);
  let under = 0;
  node.port.onmessage = (e) => {
    const d = e.data as { type?: string } | null;
    if (d && d.type === "underrun") under += 1;
  };
  return {
    node,
    push(samples: Float32Array) {
      try {
        node.port.postMessage({ type: "push", samples }, [samples.buffer]);
      } catch {
        /* 已关闭 */
      }
    },
    flush() {
      try {
        node.port.postMessage({ type: "flush" });
      } catch {
        /* 已关闭 */
      }
    },
    underruns: () => under,
    dest: () => ctx.destination,
  };
}

export interface DiveCapture {
  node: AudioWorkletNode;
  stop(): void;
}

export async function createDiveCapture(
  ctx: AudioContext,
  onChunk: (pcm: ArrayBuffer) => void,
): Promise<DiveCapture | null> {
  if (!(await ensureWorklet(ctx))) return null;
  const node = new AudioWorkletNode(ctx, "dive-capture", {
    numberOfInputs: 1,
    numberOfOutputs: 1,
    channelCount: 1,
    channelCountMode: "explicit",
    channelInterpretation: "speakers",
    outputChannelCount: [1],
  });
  node.port.onmessage = (e: MessageEvent) => {
    if (e.data instanceof ArrayBuffer) onChunk(e.data);
  };
  return {
    node,
    stop() {
      node.port.onmessage = null;
    },
  };
}
