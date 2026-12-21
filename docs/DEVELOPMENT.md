# 持续开发系统（Continuous Development System）

LAAP-dive 的开发不靠"想起来才改"，靠一条固定的流水线：

```
Issue（带验收判据） → 领活（领一条） → 分支开发 → 本地门 dev_check → 开 PR → CI 双门 → 合并 → 打标签 / 发版
```

## 1. 物料

| 物料 | 位置 |
| --- | --- |
| 任务队列 | GitHub Issues（模板 `.github/ISSUE_TEMPLATE/task.md`，必须有「验收判据」） |
| 缺陷队列 | GitHub Issues（模板 `bug.md`：复现步骤 / 期望 / 实际 / 证据） |
| 领活 / 开 PR 工具 | `scripts/devloop.py`（`status` / `next` / `pr`） |
| 本地门 | `scripts/dev_check.py`（= CI 本地版；`--web` 连前端一起） |
| CI | `.github/workflows/ci.yml`：`dev_check.py`（编译 + 自动发现全部单测）；Web typecheck + build |
| 约定 | `AGENTS.md`（硬规则）、本文件（流程） |
| PR 模板 | `.github/pull_request_template.md`（改了什么 / 为什么 / 怎么验的） |

## 2. 一轮循环

```bash
# ① 看队列
python scripts/devloop.py status

# ② 领一条（打印工作单：issue 正文 + 验收判据 + 建议分支名）
python scripts/devloop.py next

# ③ 开分支干活
git checkout -b feat/42-xxx main

# ④ 本地门（不通过不许提 PR）
python scripts/dev_check.py --web

# ⑤ 提交 + 推 + 开 PR（pr 子命令会生成 PR 描述草稿）
git add -A && git commit -m "feat: ...(#42)"
git push -u origin feat/42-xxx
python scripts/devloop.py pr 42
```

## 3. 验收的硬规则

1. **一条 issue 至少一条可验证的判据**（命令 / 断言 / 截图）。没有判据的 issue 不进 `ready`。
2. **CI 双门全绿才合并**（python + web）。
3. **PR 里必须写"怎么验的"**：跑过的命令与关键输出（数字 / PASS 行），不是"应该可以"。
4. 改了控制口契约（路由名 / 字段名）→ PR 里标 ⚠️ 破坏性变更，并保留旧字段别名。
5. 破坏性或花钱的改动（删数据、发外部消息、调用付费 API）→ issue 里先写清楚，等人点头。

## 4. 自动化的边界（诚实说明）

- **CI 不会调用任何大模型**：它只跑编译、单测、构建。费用为零，结果确定。
- **"领活 → 写代码" 这一步由 agent 做（人也可以）**。`devloop.py` 只负责把队列变成工作单、把工作单变成 PR 描述，不做决定。
- Issue 上的标签约定：`ready`（可做）、`doing`（在做，防重复领）、`blocked`（等外部条件）、`bug` / `feat` / `docs`。

## 5. 发版

```bash
# 独立包（自带 Python）—— 需要本机有 python 运行时目录
python scripts/build_dist.py --out D:/LAAP/dist/laap-dive --python-src <python 运行时目录> --zip

git tag v0.3.x && git push --tags
```

## 6. 现状与缺口

- [x] CI 文件：`.github/workflows/ci.yml`（python 任务走 `dev_check.py`：编译 + 自动发现全部单测；web typecheck/build）
- [x] dev_check / devloop / 模板 / AGENTS.md
- [x] **pre-push 本地门**：`git config core.hooksPath scripts/hooks`。这是 git 的**本地配置**，`git clone` 不会带过来——新克隆后要执行一次；推之前自动跑 `dev_check.py`；`GIT_SKIP_CHECK=1 git push` 可临时跳过。
- [!] **GitHub Actions 目前被账单拦住**：这个账号在私有仓库上的 Actions 报了 *“recent account payments have failed or your spending limit needs to be increased”*（run 50888995746，7s 失败，步骤没启动）。修好 GitHub Billing（设置付款方式/调 spending limit）后 CI 会自动生效，不需要改 workflow。在那之前，本地门（dev_check + pre-push hook）就是真门。
- [ ] 自动发版 workflow（GitHub Actions 里没有自带 Python 运行时，要另做下载 python-embed + pip 的步骤）
- [ ] 真机冒烟自动化（语音全双工需要麦克风与 key —— 不进 CI）
