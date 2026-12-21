# 2026-12-21 主控「零回调 / 不承诺自动回执」口径统一记录（T-261221-02）

> 范围：仅统一主控规则与说明口径，不改业务项目、不改非主控 Skill、不向主控会话回投。

## 结论（唯一事实源）

以 `dsh/SKILL.md` 第 89–94 行「单棒静默零回调、阻塞必报与显式接力」为唯一事实源，明确写死：

1. **普通完成零回调**：不回流、不主动通知主控、不因完成自动介入；主控不等待、不验收、不轮询。
2. **不承诺自动回执**：不说「完成后自动回执／主控会马上知道／我会补发给你」，不把「会在主控里回执」当默认机制；不得在派发 prompt 里要求或暗示执行容器完工时用 `session_send`（T3：`t3_thread_send`）回投主控。
3. **结果留在执行容器**：用户直接在该执行会话查看；主控只做派发，不盯完成。
4. **仅按需一次查询/续派**：只有用户明确查询元数据，或明确要求验收时，主控才按规则做一次必要查询/续派（验收才按需跑一次 `ceo_gate.py`）；不在后台轮询。
5. **保留原有边界**：阻塞必报（`【阻塞上报｜需主控介入】` / `[BLOCKED_NEED_CEO]`）与显式 `[接力回执：relay]` 保持不变，且明确标注它们不是普通完成回执。
6. **可直接检索的硬规则 / FAQ**：`硬规则 / FAQ｜主控派发后不承诺自动回执` 已写入 `dsh/SKILL.md`、`dsh-anywhere/SKILL.md`、DSH 参考文档、`README.md`、`AGENTS.md` 与 `claude-code/SKILL.md`。

## 改动文件清单（源仓库）

| 文件 | 关键改动 / 行号 |
| --- | --- |
| `dsh/SKILL.md` | 第 74 行「摘要落盘」；第 89–94 行零回调硬规则与 FAQ；第 106–110 行任务板/门禁改为仅用户明确要求验收时按需只读一次 |
| `dsh-anywhere/SKILL.md` | 第 61 行派发说明同步零回调口径；第 63 行 FAQ |
| `dsh/references/executive-ceo-rsi.md` | 第 26、32、41、52–53 行：阻塞必报与普通完成回执分离；摘要落盘；零回调 FAQ |
| `dsh/references/ceo-ledger-templates.md` | 第 184–185 行：零回调与 FAQ |
| `dsh/references/ceo-task-board.md` | 第 14、139、148–149、151 行：`review` 不自动通知主控；仅用户明确要求验收时跑一次门禁 |
| `README.md` | 第 16、34–38 行：摘要落盘、零回调口径与 FAQ |
| `AGENTS.md` | 第 21–22 行：新增第 6 条零回调硬规则 / FAQ |
| `claude-code/SKILL.md` | 第 23、52、63–64 行：同步零回调口径与 FAQ |
| `docs/reports/2026-12-15-anthropic-main-thread-orchestration-benchmark.md` | 第 25、48、50 行：旧「回传压缩摘要 / 高信号回执」措辞改为落盘摘要，并注明不改变普通完成零回调 |
| `scripts/test_main_control.rb` | 第 1021–1062 行：新增 20m 契约断言（硬规则/FAQ、禁止完工回投、阻塞必报分离、门禁仅按需触发） |
| `docs/reports/2026-12-21-zero-callback-rule-unification.md` | 本记录 |

## 同步方式与验证

同步脚本：`scripts/sync_skills.sh --apply`（以独立实体目录副本同步至 5 个全局目录）：

- `~/.dsh/skills/`
- `~/.gemini/config/skills/`
- `~/.claude/skills/`
- `~/.agents/skills/`
- `~/.codex/skills/`

验证命令与结果：

- `ruby scripts/test_main_control.rb`（源仓库隔离 worktree）：`Summary: 200 passed, 0 failed`
- `bash scripts/sync_skills.sh --apply`：同步 `dsh-main-control` 与 `dsh-main-control-anywhere` 全部文件（`SKILL.md`、3 个 references、6 个 scripts）
- `bash scripts/sync_skills.sh --check`：`=== RESULT: ALL CLEAN ===`（5 大全局目录均无漂移、均为非 `~/.dsh` 软链实体副本）
- `ruby scripts/test_main_control.rb --check-runtime`：`Summary: 214 passed, 0 failed`（含 5 大全局目录各 11 个规范文件 100% 逐字节一致及非 `~/.dsh` 软链校验）
- 独立逐字节核对：5 个全局目录 × 11 个规范文件 = `55/55` 与源仓库一致（Python 字节比较）。
- 说明：`~/.dsh/skills/dsh-main-control/` 下历史 `*.bak-*` 是旧备份文件，不属于同步脚本定义的规范文件、不参与 skill 加载；本次未改动它们，仅以 11 个激活文件为副本一致性口径。
