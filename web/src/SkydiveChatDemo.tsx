/** 临时演示入口（截图 / 自检用，可删）。
 *  ?open=1 进来就展开聊天框；?mic=0 不碰麦克风；?nofixed=1 让组件回到文档流里对比。 */
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import SkydiveChat from "./SkydiveChat";

const params = new URLSearchParams(window.location.search);
const open = params.get("open") === "1";
const mic = params.get("mic") !== "0";
const fixed = params.get("nofixed") !== "1";

function Demo() {
  return (
    <main style={{ minHeight: "100vh", boxSizing: "border-box", padding: "40px 48px", maxWidth: 760 }}>
      <header>
        <h1 style={{ margin: 0, fontSize: 24, fontWeight: 650, letterSpacing: ".02em" }}>LAAP Skydive Chat · 悬浮球 + 动效聊天框</h1>
        <p style={{ margin: "10px 0 0", color: "rgba(233,229,246,.62)", fontSize: 13.5, lineHeight: 1.7 }}>
          点右下角的点云球展开聊天框；球由 lorry 给的 ai-thiking-orb-and-input 的点云渲染改写而来。
          开麦之后（getUserMedia → AnalyserNode）球会随你说话的音量鼓起来、变亮；没麦就用电平模拟。
          文案与状态：待机 / 听 / 想 / 说。
        </p>
      </header>
      <SkydiveChat fixed={fixed} defaultOpen={open} mic={mic} />
    </main>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Demo />
  </StrictMode>,
);
