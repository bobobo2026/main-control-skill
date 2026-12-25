# 大衍 4.2 · 共享任务板、Outcome 记分卡与收口门禁

> 本文件是 `dsh-main-control` 的业务收口配套。**适用于多任务、多执行容器、或需要验收的项目；单轮小任务不必强行建板。**
> 所有文件只放项目内部 `ops/ceo/`，严禁打包进 `dist/`、`public/`、Nginx 静态目录或对外发布包。

## 0. 三件套各管什么

| 文件 | 作用 | 不要混淆 |
| --- | --- | --- |
| `ops/ceo/truth-board.md` | 一页纸方向、有效打法、雷区 | 给人看的方向板 |
| `ops/ceo/task-board.json` | 谁在做什么、依赖、阻塞、待验、证据 | **任务状态唯一真值** |
| `ops/ceo/outcome-scorecard.json` | 真实业务结果、基线/目标/当前、证据 | **Outcome 唯一真值**（Output 不算） |

**状态从 `review` → `done` 的唯一条件**：存在可核验证据、独立验真通过、依赖全部 `done`，并且 `ceo_gate.py` 返回 `GATE: PASS`。执行层自己说「做完了」只能设 `review`，不能直接宣布业务完成。`review` 只是待验状态，不会自动通知主控。整项交付核实与改板分开，未经门禁不得宣称正式验收通过。

---

## 1. `ops/ceo/task-board.json`

```json
{
  "schema_version": "1.0",
  "project": "<project-slug>",
  "updated_at": "2026-12-18T12:00:00+08:00",
  "tasks": [
    {
      "id": "T-261218-01",
      "title": "<可验收的任务标题>",
      "objective_id": "O1",
      "owner": "<项目名> ｜ <业务域>",
      "owner_session": "session-...",
      "status": "in_progress",
      "depends_on": [],
      "blocked_reason": "",
      "acceptance": [
        "交付产物：docs/report.md 存在并含实测数据",
        "测试：关键路径回归通过并有原始输出",
        "业务结果：O1 的 current 从 0 达到目标值"
      ],
      "evidence": [],
      "verification": {
        "verdict": "",
        "verified_by": "",
        "verified_at": ""
      }
    }
  ]
}
```

### 状态机

| status | 含义 | 必填 |
| --- | --- | --- |
| `todo` | 已登记、未开始 | id、title、depends_on、acceptance |
| `in_progress` | 已派发执行 | owner、非空 acceptance、依赖已完成 |
| `blocked` | 卡住 | blocked_reason 写清唯一断点 |
| `review` | 执行层声称完成、等独立验收 | evidence 非空、verification 对象存在 |
| `done` | 已独立验真并收口 | `verification.verdict == "pass"`、`verified_by != owner` |
| `cancelled` | 取消并写明原因 | 不能算依赖已满足 |

### evidence 的最小形态

```json
[
  {
    "kind": "artifact",
    "ref": "docs/report.md",
    "note": "交付报告与数据口径"
  },
  {
    "kind": "test",
    "ref": "npm test — 42 passed; 原始输出见 logs/test-20261218.txt",
    "note": "关键路径回归"
  },
  {
    "kind": "review",
    "ref": "session-<独立验真会话 id>",
    "verdict": "pass",
    "verified_by": "独立验真容器"
  }
]
```

- `kind` 只接受 `artifact` / `test` / `review` / `external` / `note`；`note` 不能单独充当证据。
- `artifact` 的本地相对路径会被门禁按 `--project-root` 核对是否真的存在。
- 关键/高风险交付必须用独立验真（`verified_by` 不能等于 `owner`）；门禁只查结构，不能代替你看原始证据。
- 没有测试的任务（内容、运营等）可用 `external` 或 `review` 替代，但不能只写一句「已完成」。

---

## 2. `ops/ceo/outcome-scorecard.json`

```json
{
  "schema_version": "1.0",
  "project": "<project-slug>",
  "as_of": "2026-12-18",
  "outcomes": [
    {
      "id": "O1",
      "title": "本月真实付费订单",
      "metric": "paid_orders_30d",
      "direction": "increase",
      "baseline": 0,
      "target": 10,
      "current": 3,
      "unit": "单",
      "evidence": [
        {
          "source": "线上订单数据库 / Stripe 后台",
          "ref": "logs/orders-20261218.json",
          "sampled_at": "2026-12-18T11:00:00+08:00"
        }
      ],
      "verified_by": "独立验真容器",
      "verified_at": "2026-12-18T11:05:00+08:00"
    }
  ]
}
```

- `direction` 接受 `increase` / `decrease` / `zero`。门禁会按当前值算出 `met` / `not_met`；**这份结果只是机械比对，不是业务真实性背书**。
- 每条 outcome 必须有 `ref` 和 `sampled_at` 的真实证据；禁止拿 commit 数、派发数、写了几页当成 outcome。
- 记分卡是常驻视角；`weekly-state.json` 仍是老板主动要求周度复盘时才用的按需账本，数字冲突时以有证据的记分卡为准。

---

## 3. 收口门禁（主控只读运行）

```bash
python3 "${DSH_SKILL_DIR:-$HOME/.dsh/skills/dsh-main-control}/scripts/ceo_gate.py" \
  --board ops/ceo/task-board.json \
  --scorecard ops/ceo/outcome-scorecard.json \
  --project-root . --format text
```

- 退出码 `0`：`GATE: PASS`；`1`：`GATE: FAIL`（必须打回执行层补齐）；`2`：文件缺失/JSON 不合法等输入错误。
- **仅当老板明确要求验收时**，主控才对 `review` 任务**只读运行一次**；执行层置 `review` 或容器普通完成本身不触发自动验收，不轮询；看到 `FAIL` 不得对老板说「已完成」，把缺口原样发回执行容器修复；`PASS` 后才能把任务转为 `done`。
- 门禁不执行测试、不验证业务数字真伪，也不替代 Fresh Eyes 独立验真。**一手证据 + 独立验真 + 门禁结构检查三件都要。**
- T3 运行时脚本路径用 `~/.gemini/config/skills/dsh-main-control/scripts/ceo_gate.py`；DSH 用 `~/.dsh/skills/dsh-main-control/scripts/ceo_gate.py`（5 大全局目录都有实体副本）。

### 最简使用流程

1. **派发前**：主控把任务登记为 `todo`（写清 `acceptance`、`depends_on`、`owner`），再派执行容器。
2. **执行中**：执行容器把状态改为 `in_progress`，遇阻改 `blocked` 并写 `blocked_reason`。
3. **宣称完成**：执行容器写 `review`，填 `evidence`；不能直接写 `done`。
4. **验收（仅老板明确要求时）**：独立验真填 `verification`；主控按需跑一次 `ceo_gate.py`。
5. **收口/回炉**：`PASS` 才能置 `done`；`FAIL` 则把错误记录发回执行容器。随后只拿一手结果更新 `outcome-scorecard.json`。

> **派发与交付 FAQ**　按下一步谁能决定分工。派发成功给每项任务号、真实业务专线的任务直达链接及跟进位置，派发失败明说，随后立即结束主控轮次。多线也不等待、不轮询、不设定时器、不让代理代等。专线负责到底，用户在执行会话直聊、补信息和验收，普通完成静默，执行层更新共享文档中的经验和证据。仅主控决策、依赖协调或下一棒、重大阻塞、用户明确要汇总时预先写清触发条件。仅用当前宿主真实且获授权的异步事件或显式单次请求，不跨宿主、不双发。按委托、线程、轮次和事件核对，去重防循环，一次简报附链接，区分失败、待验和已验真。无通道先说明不能保证离线通知，待决事项、证据和链接留在执行会话及共享记录，下次用户找主控时按需查证接续。
