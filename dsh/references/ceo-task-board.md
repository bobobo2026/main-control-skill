# 大衍 5.0 · 共享任务板、Outcome 记分卡与收口门禁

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

## 3. 收口门禁（独立验收专线运行）

```bash
python3 "${DSH_SKILL_DIR:-$HOME/.dsh/skills/dsh-main-control}/scripts/ceo_gate.py" \
  --board ops/ceo/task-board.json \
  --scorecard ops/ceo/outcome-scorecard.json \
  --project-root . --format text
```

- 退出码 `0`：`GATE: PASS`；`1`：`GATE: FAIL`（必须打回执行层补齐）；`2`：文件缺失/JSON 不合法等输入错误。
- **仅当老板明确要求验收时**，由独立验收专线对 `review` 任务**只读运行一次**；执行层置 `review` 或容器普通完成本身不触发自动验收，不轮询；看到 `FAIL` 不得对老板说「已完成」，把缺口原样发回执行容器修复；`PASS` 后才能把任务转为 `done`。
- 门禁不执行测试、不验证业务数字真伪，也不替代 Fresh Eyes 独立验真。**一手证据 + 独立验真 + 门禁结构检查三件都要。**
- T3 运行时脚本路径用 `~/.gemini/config/skills/dsh-main-control/scripts/ceo_gate.py`；DSH 用 `~/.dsh/skills/dsh-main-control/scripts/ceo_gate.py`（5 大全局目录都有实体副本）。

### 最简使用流程

1. **接单登记**：主控派单，由执行线登记为 `todo`（写清 `acceptance`、`depends_on`、`owner`）。
2. **执行中**：执行容器把状态改为 `in_progress`，遇阻改 `blocked` 并写 `blocked_reason`。
3. **宣称完成**：执行容器写 `review`，填 `evidence`；不能直接写 `done`。
4. **验收（仅老板明确要求时）**：独立验真填 `verification`；独立验收线按需跑一次 `ceo_gate.py`。
5. **收口/回炉**：`PASS` 才能置 `done`；`FAIL` 则把错误记录发回执行容器。随后只拿一手结果更新 `outcome-scorecard.json`。

> **判断后就行动**　已委托且授权内可推进，当轮实际派发给执行线直接做，证据不足先派核实或低成本小试，不等用户说「可以」。明确投递失败自主换合规路径，状态不明先查重。仅征求意见不派，费用、重大风险、本人必办守原边界。按任务给可点入口和有据状态，注明最后核实时间与真实缺口。只凭对应投递回执称已派，只凭业务实证称已验，复盘不算成果，不编造动作、数量或时间。仅需本人时给最小动作，自然简短。
**主控只派活**　仅登记主控受限。只准理解、决策、拆分、核角色与授权、查会话、派单、核对会话中的交付凭据及简报。业务首步也派给持久专线，包括查文件或录音、读库、搜索、浏览器、写作、试跑和验收执行。短追问、压缩恢复、无可用线或派发失败都不代做。执行角色直接承办，不递归派单。常规操作静默核权，派单、换线和重试在同一委托内沿用本人已给的明确许可，主控和执行端不重复请示。本机浏览器仍须符合用户专门偏好，按任务分标签、优先 AI 专窗、后台免抢焦点。禁令、撤销和宿主限制优先，调度权不含资金、本人验证、重大风险或外发。

**派单模型下限**　所有项目的主控派单最低 GPT-6.3 Astra medium。按复杂度、风险、不确定性、专业及模态要求、失败代价取最高档。常规和轻量验收用 medium，专业、跨模块或图像与音频任务至少 high，疑难、高风险至少 xhigh。能力不足逐级上调，失败重试只升不降。新建、复用、换线、重试与拆分各单逐轮核实模型和推理力度。禁止 Sol、Luna、Terra、旧版 Astra、低推理、未核实默认值及推定等价。宿主按其真实能力选型，缺合规档先换可用路径，全都受限就停止派单并说明。请求与实际轮次都达标且一致才能确认。

**事件与收尾**　派出当前能做的事项，核签收给链接，无独立工作即结束本轮。等结果靠真实回执，约定交付、本人介入或依赖就绪按授权及时回传。等时间只用本人已授权的独立业务定时，先查重并复用，缺项才按指定时间或频率创建。回读核对标识、业务、目标、时区、下次时间和启用状态后才承诺。失败、不可用或不明就说未确认并结束。按原约定区分先到即办、两者齐备与分期交付，同一动作只认领一次。主控和专线均禁止长暂停、轮询、代理代等或变相保活，不用持续模式提示充当调度器，不建催单任务。保留有界前台执行和初始化。

> **派发与交付 FAQ**　用户本人可核的长期授权跨批次沿用，现有及以后登记的主控仅在各自项目内自主新建、复用、派发和回传，不重复请示。每次动作前重查本宿主授权、项目限制及工具条件，撤销立即约束在途未发动作，当次禁发优先。安装不授予权限，不跨宿主、跨项目，不扩及外发、付费、危险操作或定时。派单写明任务号、用户最终目标、必要证据、责任线与触发条件。派发成功给真实任务直达链接，派发失败且无合规路径才说明影响，立即结束主控轮次。多线也不等待、不轮询、不让代理代等。独立并行分项分会话。首报逐项给真实入口，主控管分工与整体进度，用户在执行会话直聊、看交付、决定跟进。普通交付留原会话，获权时只报状态和链接，同批合并，不复读、不主动派返工。仅明确委托汇报或旧单有约定时，必要结果验真后主动通知一次。故障、真实审批或本人必办及时说明，给最小动作和链接，保留约定的后续交付。依赖协调或重大阻塞及时唤醒主控，自行可解不打扰。派前核实同宿主权限及主控结束后的可达性，临时代理完工不保证唤醒。优先有权回传的持久专线，只用获授权的异步事件或显式单次请求，按委托和事件去重防循环。无通道在派单时即说明不能保证离线通知，失败留断点、证据与可接续记录。
