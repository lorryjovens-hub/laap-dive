/** 桌面悬浮球页面：只有球和聊天框，没有演示页的标题与说明。 */
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import SkydiveChat from "./SkydiveChat";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <SkydiveChat defaultOpen mic title="Aris" subtitle="LAAP-dive" />
  </StrictMode>,
);
