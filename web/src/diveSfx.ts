/**
 * LAAP-dive 音效 —— 点击 / 响应提示音。
 * 现场用 WebAudio 合成（不加载任何音频文件，零资源）。
 *
 * 统一走 playSfx(name)，无 AudioContext 或出错时静默不响（音效是锦上添花，不能影响主流程）。
 */

export type SfxName = "tap" | "open" | "close" | "send" | "receive" | "error";

let ac: AudioContext | null = null;
let out: GainNode | null = null;

function ensure(): AudioContext | null {
  try {
    if (!ac) {
      const C =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!C) return null;
      ac = new C();
      out = ac.createGain();
      out.gain.value = 0.3;
      out.connect(ac.destination);
    }
    if (ac.state === "suspended") void ac.resume();
    return ac;
  } catch {
    return null;
  }
}

/** 一个带指数衰减的短音（at = 相对现在的延迟秒）。 */
function tone(
  freq: number,
  at: number,
  dur: number,
  gain = 0.4,
  type: OscillatorType = "sine",
  slideTo?: number,
): void {
  const c = ensure();
  if (!c || !out) return;
  try {
    const t0 = c.currentTime + at;
    const o = c.createOscillator();
    const g = c.createGain();
    o.type = type;
    o.frequency.setValueAtTime(freq, t0);
    if (slideTo) o.frequency.exponentialRampToValueAtTime(slideTo, t0 + dur);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(gain, t0 + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    o.connect(g);
    g.connect(out);
    o.start(t0);
    o.stop(t0 + dur + 0.03);
  } catch {
    /* ignore */
  }
}

export function playSfx(name: SfxName): void {
  switch (name) {
    case "tap": // 轻点：一颗短促的滑音
      tone(920, 0, 0.09, 0.32, "triangle", 1320);
      break;
    case "open": // 展开聊天框：上行三连
      tone(523, 0, 0.12, 0.28);
      tone(659, 0.05, 0.14, 0.26);
      tone(784, 0.1, 0.24, 0.2);
      break;
    case "close": // 收起：下行两连
      tone(784, 0, 0.1, 0.22);
      tone(523, 0.05, 0.18, 0.18);
      break;
    case "send": // 发出去：短促上扬
      tone(700, 0, 0.07, 0.26, "triangle", 940);
      break;
    case "receive": // 对方回应：三音叮咚
      tone(1046, 0, 0.16, 0.26);
      tone(1318, 0.08, 0.18, 0.22);
      tone(1568, 0.16, 0.3, 0.18);
      break;
    case "error":
      tone(220, 0, 0.2, 0.26, "sawtooth", 160);
      break;
    default:
      break;
  }
}
