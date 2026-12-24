/**
 * Skydive 点云球 —— 改写自 lorry 给的 ai-thiking-orb-and-input.tsx（createOrb / DOT_LIST / COLORS）。
 *
 * 只保留「画球」这一段：点云球壳 + 扫光 + 脉动，渲染参数（P）由调用方逐帧喂。
 * 与原件的差别有三处，都是为「悬浮球 + 感知人说话」服务：
 *   1. 渲染循环交给调用方（一个 rAF 统一驱动球与电平），这里只暴露 draw(dt)。
 *   2. 新增 P.level（0..1 外部电平）：说话时球壳变亮、半径鼓一点，没人说话时按呼吸走。
 *   3. 颜色按 state 的 tint 现算（原件是写死的白→绿），这样四态能换色。
 */

export interface OrbState {
  k: number; // 0..1 由隐到显（球壳逐点长出）
  alpha: number; // 0..1 整体透明度
  spin: number; // rad/s 自转
  rot: number; // 当前角度（内部累加）
  sweep: number; // 0..1 扫光（把球壳扫亮一遍）
  pop: number; // 尺寸系数
  vortex: number; // 漩涡
  gain: number; // 亮斑增益
  floor: number; // 打底亮度
  rad: number; // 半径放大
  prog: number; // 0..3 灯效程序
  level: number; // 0..1 外部电平（语音）
}

export function createOrbState(): OrbState {
  return { k: 0, alpha: 0, spin: 0, rot: 0, sweep: 0, pop: 1, vortex: 0, gain: 1, floor: 0, rad: 0, prog: 0, level: 0 };
}

const TAU = Math.PI * 2;
const RINGS = 16;
const CANVAS = 260;
const ORB_R = 66;
const G_STEPS = 24;
const A_STEPS = 48;

const clamp01 = (v: number) => (v < 0 ? 0 : v > 1 ? 1 : v);
const lerp = (a: number, b: number, t: number) => a + (b - a) * t;
const easeOut = (t: number) => 1 - Math.pow(1 - t, 3);

function mulberry32(a: number) {
  return function () {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** 16 圈、每圈点数按 cos 纬度开方——和原件同一套壳。 */
const DOT_LIST = (() => {
  const rand = mulberry32(7);
  const out: { x: number; y: number; z: number; u: number; seed: number }[] = [];
  for (let k = 0; k < RINGS; k++) {
    const y = 1 - ((k + 0.5) / RINGS) * 2;
    const r = Math.sqrt(1 - y * y);
    const m = Math.max(4, Math.round(30 * r));
    for (let j = 0; j < m; j++) {
      const a = (j / m) * TAU + k * 0.35;
      out.push({ x: Math.cos(a) * r, y, z: Math.sin(a) * r, u: (1 - y) / 2, seed: rand() * 6.283 });
    }
  }
  return out;
})();

const N = DOT_LIST.length;
const DX = Float32Array.from(DOT_LIST, (d) => d.x);
const DY = Float32Array.from(DOT_LIST, (d) => d.y);
const DZ = Float32Array.from(DOT_LIST, (d) => d.z);
const DU = Float32Array.from(DOT_LIST, (d) => d.u);
const DS = Float32Array.from(DOT_LIST, (d) => d.seed);

function hexToRgb(hex: string): [number, number, number] {
  const raw = (hex || "#a8e3df").replace("#", "");
  const full = raw.length === 3 ? raw.split("").map((c) => c + c).join("") : raw;
  const n = Number.parseInt(full, 16) || 0;
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

/** 颜色表缓存：靠 tint 分桶，换色只重算一次。 */
const colorCache = new Map<string, string[]>();
function buildColors(tint: string): string[] {
  const hit = colorCache.get(tint);
  if (hit) return hit;
  const [tr, tg, tb] = hexToRgb(tint);
  const out: string[] = [];
  for (let gi = 0; gi <= G_STEPS; gi++) {
    const g = gi / G_STEPS;
    // 亮部（未扫光）近白；暗部（扫光后）不是发黑而是回到 tint 本色（原来 darkend 到 0.62×，深底上看起来发死）
    const r = Math.round(lerp(248, tr, g));
    const gg = Math.round(lerp(248, tg, g));
    const b = Math.round(lerp(255, tb, g));
    for (let ai = 0; ai <= A_STEPS; ai++) out.push(`rgba(${r},${gg},${b},${(ai / A_STEPS).toFixed(3)})`);
  }
  colorCache.set(tint, out);
  return out;
}

export interface DottedOrb {
  P: OrbState;
  /** 喂一帧：dt 秒。调用方的 rAF 循环里直接调。 */
  draw(dt: number): void;
  /** 换 tint（四态变色）。 */
  setTint(tint: string): void;
  reset(): void;
  destroy(): void;
}

export function createDottedOrb(canvas: HTMLCanvasElement): DottedOrb {
  const ctx = canvas.getContext("2d");
  const P = createOrbState();
  let COLORS = buildColors("#a8e3df");
  let tint = "#a8e3df";

  let dprNow = 1;
  if (ctx) {
    dprNow = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.round(CANVAS * dprNow);
    canvas.height = Math.round(CANVAS * dprNow);
    ctx.setTransform(dprNow, 0, 0, dprNow, 0, 0);
  }

  /* 2026-12-22 光棱改在离屏画布上画，再用椭圆径向 alpha 把边缘柔掉。
   * 为什么：之前是硬 clip（ctx.ellipse → clip）—— 浅色底/窗口边上那道被切断的
   * 椭圆边就是「难看的色块」。硬边色块换不掉颜色，只能换「怎么收边」：
   * 中心不透明 → 边缘渐变到 0，轮廓自己化开，不再有剪出来的硬边。
   * 必须离屏：destination-in 会作用于整张画布，直接在主画布上做会把已经画好的
   * bloom 一起擦掉。 */
  const OFF = document.createElement("canvas");
  OFF.width = canvas.width;
  OFF.height = canvas.height;
  const octx = OFF.getContext("2d");
  if (octx) octx.setTransform(dprNow, 0, 0, dprNow, 0, 0);

  const lit = new Float32Array(N);
  const SX = new Float32Array(N);
  const SY = new Float32Array(N);
  const SR = new Float32Array(N);
  const SD = new Float32Array(N);
  const SC = new Int16Array(N);
  const pw = [1, 0, 0, 0];
  let time = 0;

  const reset = () => {
    Object.assign(P, createOrbState());
    lit.fill(0);
    pw[0] = 1;
    pw[1] = 0;
    pw[2] = 0;
    pw[3] = 0;
    time = 0;
  };

  const S = 0.6;
  const CP = Math.cos(0.35);
  const SP = Math.sin(0.35);
  const C0 = CANVAS / 2;

  /* ── 光棱（彩虹光团）：照 lorry 给的参考图 ──────────────────────────
   * 横向压扁的透镜头：上绿、左蓝、右粉、下橙、右下紫、核心白，再加一道细亮线。
   * 多团径向渐变 + globalCompositeOperation='lighter' 叠出来（不开 filter:blur，
   * 渐变本身是软的，边缘也更像光而不是糊）。每团各带呼吸相位；整体亮度/尺寸随 level 变。 */
  type Lobe = { x: number; y: number; r: number; rgb: [number, number, number]; a: number; ph: number };
  const LENS = 0.42;
  const LOBES: Lobe[] = [
    { x: 0, y: -44, r: 106, rgb: [76, 255, 128], a: 0.66, ph: 0.0 },     // 上绿
    { x: -52, y: -2, r: 66, rgb: [96, 176, 255], a: 0.62, ph: 1.1 },     // 左蓝
    { x: 46, y: 0, r: 70, rgb: [255, 108, 228], a: 0.64, ph: 2.2 },      // 右粉
    { x: 0, y: 40, r: 96, rgb: [255, 150, 44], a: 0.66, ph: 3.0 },       // 下橙
    { x: 36, y: 30, r: 58, rgb: [178, 84, 255], a: 0.58, ph: 4.1 },      // 右下紫
    { x: 0, y: 0, r: 70, rgb: [255, 250, 240], a: 0.82, ph: 5.0 },       // 核心白
  ];

  const LENS_RX = 118; // 镜片半径（canvas 260 的一半 130 留 12px 余量，不触边）

  /** 镜片外面的光晕（bloom）：没有它，球就只是椭圆里的一块彩色，深底上不够「亮」。 */
  const drawBloom = (t: number, lvl: number, alphaMul: number) => {
    if (!ctx) return;
    ctx.save();
    ctx.translate(C0, C0);
    ctx.scale(1, LENS);
    ctx.globalCompositeOperation = "lighter";
    const pulse = 0.86 + 0.14 * Math.sin(t * 1.7);
    const g = ctx.createRadialGradient(0, 0, 6, 0, 0, 132);
    g.addColorStop(0, `rgba(186, 152, 255, ${((0.30 + 0.24 * lvl) * pulse * alphaMul).toFixed(3)})`);
    g.addColorStop(0.42, `rgba(104, 170, 255, ${((0.16 + 0.14 * lvl) * alphaMul).toFixed(3)})`);
    g.addColorStop(0.72, `rgba(255, 170, 210, ${((0.07 + 0.08 * lvl) * alphaMul).toFixed(3)})`);
    g.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(0, 0, 132, 0, TAU);
    ctx.fill();
    ctx.restore();
  };

  const drawSpectrum = (t: number, lvl: number, alphaMul: number) => {
    if (!ctx || !octx) return;
    octx.clearRect(0, 0, CANVAS, CANVAS);
    octx.save();
    octx.translate(C0, C0);
    octx.scale(1, LENS);
    octx.globalCompositeOperation = "lighter";
    const grow = 1.0 + 0.32 * lvl;
    const bright = 0.98 + 0.55 * lvl + 0.08 * Math.sin(t * 2.1);
    for (const l of LOBES) {
      const br = 1 + 0.07 * Math.sin(t * 1.4 + l.ph);
      const r = l.r * br * grow;
      const y = l.y / LENS; // 被 scale(1, LENS) 压扁后回到屏幕上的位置
      const g = octx.createRadialGradient(l.x, y, 0, l.x, y, r);
      const [rr, gg, bb] = l.rgb;
      const a = Math.min(1, l.a * bright * 1.25) * alphaMul;
      g.addColorStop(0, `rgba(${rr},${gg},${bb},${a.toFixed(3)})`);
      g.addColorStop(0.55, `rgba(${rr},${gg},${bb},${(a * 0.42).toFixed(3)})`);
      g.addColorStop(1, `rgba(${rr},${gg},${bb},0)`);
      octx.fillStyle = g;
      octx.beginPath();
      octx.arc(l.x, y, r, 0, TAU);
      octx.fill();
    }
    // 穿过中心的一道细亮线（参考图里那条光缝）
    const lg = octx.createLinearGradient(-96, 0, 96, 0);
    const la = Math.min(1, (0.42 + 0.4 * lvl) * alphaMul);
    lg.addColorStop(0, "rgba(255,255,255,0)");
    lg.addColorStop(0.32, `rgba(255,255,255,${(la * 0.5).toFixed(3)})`);
    lg.addColorStop(0.5, `rgba(255,255,255,${la.toFixed(3)})`);
    lg.addColorStop(0.68, `rgba(255,255,255,${(la * 0.5).toFixed(3)})`);
    lg.addColorStop(1, "rgba(255,255,255,0)");
    octx.fillStyle = lg;
    octx.beginPath();
    octx.ellipse(0, 0, 92, 5, 0, 0, TAU);
    octx.fill();
    octx.restore();

    // 柔化椭圆边缘：中心 1 → 边缘 0（destination-in，保留中心颜色，收掉硬边）
    octx.save();
    octx.globalCompositeOperation = "destination-in";
    octx.translate(C0, C0);
    octx.scale(1, LENS);
    const mask = octx.createRadialGradient(0, 0, 0, 0, 0, LENS_RX);
    mask.addColorStop(0, "rgba(0,0,0,1)");
    mask.addColorStop(0.55, "rgba(0,0,0,1)");
    mask.addColorStop(0.82, "rgba(0,0,0,0.62)");
    mask.addColorStop(0.95, "rgba(0,0,0,0.16)");
    mask.addColorStop(1, "rgba(0,0,0,0)");
    octx.fillStyle = mask;
    octx.beginPath();
    octx.arc(0, 0, LENS_RX, 0, TAU);
    octx.fill();
    octx.restore();

    // 叠回主画布（lighter 保持「光」的观感）
    ctx.save();
    ctx.globalCompositeOperation = "lighter";
    ctx.drawImage(OFF, 0, 0, CANVAS, CANVAS);
    ctx.restore();

    // 棱线：一条很淡的细边把镜片轮廓轻轻收住（白色 alpha，浅底上不可见，深底上是细光边）
    const rim = ctx.createLinearGradient(C0 - LENS_RX, C0, C0 + LENS_RX, C0);
    const ra = Math.min(1, 0.16 + 0.34 * lvl) * alphaMul;
    rim.addColorStop(0, "rgba(255,255,255,0.04)");
    rim.addColorStop(0.5, `rgba(255,255,255,${ra.toFixed(3)})`);
    rim.addColorStop(1, "rgba(255,255,255,0.04)");
    ctx.save();
    ctx.strokeStyle = rim;
    ctx.lineWidth = 1.3;
    ctx.beginPath();
    ctx.ellipse(C0, C0, LENS_RX - 0.6, (LENS_RX - 0.6) * LENS, 0, 0, TAU);
    ctx.stroke();
    ctx.restore();
  };

  const draw = (dt: number) => {
    if (!ctx) return;
    ctx.clearRect(0, 0, CANVAS, CANVAS);
    if (P.alpha <= 0.002) return;

    const speed = 1;
    const d = dt * speed;
    time += d;
    P.rot += P.spin * d;

    // 光晕在裁切外面；光棱先铺在底下，点云球壳浮在光上
    drawBloom(time, clamp01(P.level), P.alpha);
    drawSpectrum(time, clamp01(P.level), P.alpha);

    const yaw = P.rot + P.vortex;
    const cyw = Math.cos(yaw);
    const syw = Math.sin(yaw);
    const stepW = d / 0.35;
    for (let q = 0; q < 4; q++) {
      const dv = (q === P.prog ? 1 : 0) - pw[q];
      pw[q] += Math.abs(dv) <= stepW ? dv : dv > 0 ? stepW : -stepW;
    }
    const decay = Math.exp(-d / 0.5);
    const h0 = (time * 300) % N;
    const h3 = (time * 480) % N;
    const a1 = time * 0.8;
    const b1 = Math.sin(time * 0.5) * 0.9;
    const f1x = Math.cos(b1) * Math.cos(a1);
    const f1y = Math.sin(b1);
    const f1z = Math.cos(b1) * Math.sin(a1);
    const a2 = time * 0.55 + 2.1;
    const b2 = Math.cos(time * 0.42) * 0.9;
    const f2x = Math.cos(b2) * Math.cos(a2);
    const f2y = Math.sin(b2);
    const f2z = Math.cos(b2) * Math.sin(a2);
    const lat = Math.sin(time * 2.2);
    const swirlK = P.vortex * 1.5;

    // 电平驱动的三处：壳更亮、半径略膨胀、亮斑增益高
    const level = clamp01(P.level);
    const levelGain = 1 + 0.85 * level;
    const levelRad = 1 + 0.22 * level;

    for (let n = 0; n < N; n++) {
      const dx = DX[n];
      const dy = DY[n];
      const dz = DZ[n];
      const u = DU[n];

      let pulse = 0;
      if (pw[0] > 0.001) {
        let dd = Math.abs(n - h0);
        if (dd > N - dd) dd = N - dd;
        const v = Math.max(0, 1 - dd / 16);
        pulse = Math.max(pulse, v * v * pw[0]);
      }
      if (pw[1] > 0.001) {
        const v1 = Math.max(0, (dx * f1x + dy * f1y + dz * f1z - 0.72) / 0.28);
        const v2 = Math.max(0, (dx * f2x + dy * f2y + dz * f2z - 0.72) / 0.28);
        const v = Math.max(v1, v2);
        pulse = Math.max(pulse, v * v * pw[1]);
      }
      if (pw[2] > 0.001) {
        const e = dy - lat;
        const v = Math.max(0, 1 - (e * e) / 0.02);
        pulse = Math.max(pulse, v * v * pw[2]);
      }
      if (pw[3] > 0.001) {
        let dd = Math.abs(n - h3);
        if (dd > N - dd) dd = N - dd;
        const v = Math.max(0, 1 - dd / 22);
        pulse = Math.max(pulse, v * v * pw[3]);
      }
      const l = Math.max(lit[n] * decay, pulse * P.gain);
      lit[n] = l;

      const ki = clamp01(P.k * (1 + S) - S * u);
      if (ki <= 0.001) {
        SC[n] = -1;
        continue;
      }
      const eo = easeOut(ki);
      const kk = eo * P.pop * levelRad;

      const x1 = dx * cyw + dz * syw;
      const z1 = -dx * syw + dz * cyw;
      const y2 = dy * CP - z1 * SP;
      const z2 = dy * SP + z1 * CP;
      const f = 2.8 / (2.8 - z2);
      const depth = (z2 + 1) / 2;
      let ox = x1 * ORB_R * kk * f;
      let oy = -y2 * ORB_R * kk * f;
      if (swirlK > 0.001) {
        const sw = (1 - ki) * swirlK;
        const cc = Math.cos(sw);
        const ss = Math.sin(sw);
        const tx = ox * cc - oy * ss;
        oy = ox * ss + oy * cc;
        ox = tx;
      }

      const g = clamp01((P.sweep * 1.4 - u) / 0.4);
      let a =
        0.14 +
        0.04 * Math.sin(DS[n] + time * 1.6) * (1 - g) +
        0.36 * depth * depth +
        0.8 * l * (1 - g) +
        g * (0.6 + 0.4 * depth) +
        2 * g * (1 - g);
      a = Math.max(a, P.floor * (0.7 + 0.3 * depth));
      a = a * levelGain;
      if (a > 1) a = 1;
      a *= eo * P.alpha;

      SX[n] = C0 + ox;
      SY[n] = C0 + oy;
      SD[n] = depth;
      SR[n] = (1.3 * (0.45 + 0.75 * depth) * f + 1.05 * l + g * 0.3) * (1 + P.rad) * (0.4 + 0.6 * eo) * (1 + 0.3 * level);
      const ai = Math.round(a * A_STEPS);
      const gi = Math.round(g * G_STEPS);
      SC[n] = ai <= 0 ? -1 : gi * (A_STEPS + 1) + ai;
    }

    for (let pass = 0; pass < 2; pass++) {
      for (let n = 0; n < N; n++) {
        const c = SC[n];
        if (c < 0) continue;
        if ((SD[n] >= 0.5) !== (pass === 1)) continue;
        ctx.fillStyle = COLORS[c];
        ctx.beginPath();
        ctx.arc(SX[n], SY[n], SR[n], 0, TAU);
        ctx.fill();
      }
    }
  };

  return {
    P,
    draw,
    setTint(next: string) {
      if (next === tint) return;
      tint = next;
      COLORS = buildColors(next);
    },
    reset,
    destroy() {
      Object.assign(P, createOrbState());
    },
  };
}

export const ORB_CANVAS = CANVAS;
