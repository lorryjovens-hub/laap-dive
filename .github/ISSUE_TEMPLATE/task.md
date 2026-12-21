---
name: 任务（带验收判据）
about: 一件要做的开发任务：背景 + 要做什么 + 怎么算做完
labels: task
---

## 背景

<!-- 为什么做这件事。可以贴现象、日志、截图路径。 -->

## 要做什么

<!-- 一句话说清；可分点。 -->

## 验收判据

<!-- 必填：命令 / 断言 / 数字 / 截图。没有判据的 issue 不进 ready。 -->
- [ ]
- [ ]

## 边界

- [ ] 不动控制口契约（`/config` `/status` `/tool` `/say` `/history/*` `/screen/*` `/proactive`）
- [ ] 单测用临时 state（`LAAP_DIVE_STATE_DIR`），不碰真 `_state/`
