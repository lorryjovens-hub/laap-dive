# 参与 LAAP-dive 开发

流程的完整说明在 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)；硬规则在 [AGENTS.md](AGENTS.md)。这里只放最短的版本。

## 最短路径

1. **开 issue**（用任务模板，写清「验收判据」），打 `ready` 标签。
2. **领活**：`python scripts/devloop.py next --claim` → 按打印出来的分支名切分支。
3. **开发**：小步提交；改前端要 `npm run build`；别碰 `_state/`。
4. **过门**：`python scripts/dev_check.py --web`（= CI 本地版）。
5. **开 PR**：`python scripts/devloop.py pr <issue#>` 生成描述草稿 → `gh pr create --body-file .pr-body-<n>.md`。
6. **等 CI 绿**，合并；删分支。

## 提交信息

`feat: … (#12)` / `fix: … (#13)` / `docs: …` / `chore: …`

## 不能做的事

- 不提交 `_state/`、密钥、日志、`web/dist`、`node_modules`。
- 不删、不改名控制口路由 / WS 事件 / `_state` 字段（先加别名）。
- 不用 `except Exception: pass` 吞异常。
- 不在 CI 里调大模型 / 花钱。
