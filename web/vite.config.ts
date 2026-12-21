import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// LAAP-dive 前端构建：两个页面。
//   skydive-chat-demo.html  聊天框演示页（浏览器直接打开）
//   skydive-ball.html       桌面悬浮球页（pywebview 窗口载入）
// 用法：cd web && npm run build  → 产物在 web/dist（launcher.py 用它的父目录做静态根）
export default defineConfig({
  plugins: [react()],
  base: "./",
  build: {
    outDir: "dist",
    emptyOutDir: true,
    rollupOptions: {
      input: {
        demo: "skydive-chat-demo.html",
        ball: "skydive-ball.html",
      },
    },
  },
});
