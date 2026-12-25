# 大衍 4.1 · 一页纸共享真相板与按需复盘账本模板（`ops/ceo/`）

> **定位说明**：以下为**按需取用的轻量化共享真相板与可选复盘账本模板**。`ops/ceo/` 由项目执行容器**写入维护**（一页纸真相板各业务线只改自己那一格），大衍（主控）可随时**只读查阅**用于 1 秒看真数复盘与决策，**严禁进入任何公开构建或部署产物（如 `dist/`、`public/`）**。
>
> **硬红线（后台自主推进已关闭）**：主控默认关闭一切后台自主推进，**严禁擅自为主控创建任何推进类或周目标催问类 `schedule_task`**；以下账本与核算脚本仅在老板发消息下达任务、或老板主动要求复盘/定目标时按需启用。

> 配套新增：共享任务板 `task-board.json`、Outcome 记分卡 `outcome-scorecard.json` 与收口门禁见 [`ceo-task-board.md`](./ceo-task-board.md)。

---

## 0. `ops/ceo/truth-board.md` 一页纸共享真相板模板（大衍 4.1 · 推荐按需启用）

> **核心纪律 — Output / Outcome 强分离**：
> - **Output（执行产出）**：发了多少页、改了多少代码、跑了多少任务——仅记录动作量，绝不冒充业务达成；
> - **Outcome（真实业务结果）**：真实点击、转化、收入、过审、线上零报错——**仅允许一手外部实证数据或 Fresh Eyes 独立验真改写**，彻底锁死执行层自评高分自欺欺人。
> - **轻量化分工**：在长期推进或多线程协同项目中按需启用；执行容器只改自己所属那一格，主控随时只读 1 秒对齐全局大脑与老板直聊进展，防上下文压缩失忆（`Memory-Before-Truncation`）。

```markdown
# <项目名> 一页纸共享真相板（Truth Board · 仅内部使用）

> 最后校准：YYYY-MM-DD HH:MM ｜ 规则：仅一手外部实证或 Fresh Eyes 独立验真可改写 Outcome

## 1. 本周目标与真实 Outcome 快照（Output ≠ Outcome）
| 目标 | 真实 Outcome（仅一手实证/独立验真） | 近期 Output（动作量，不计完成率） | 证据出处与采样时间 |
| --- | --- | --- | --- |
| O1：<核心业务目标> | <实测转化/点击/收入/过审数> | <上线页数/改码提交数> | <分析后台/生产日志/验真线程> |

## 2. 在跑 / 阻塞事项与所属业务线（含老板直聊进展同步）
| 业务线容器 | 状态 | 当前事项 / 阻塞断点 | 同步来源（派发 / 老板直聊） |
| --- | --- | --- | --- |
| <项目名> ｜ <业务域> | running / blocked / done | <精确进展或唯一卡点> | <主控派发 / 老板直聊后回读> |

## 3. 已验证有效打法（Keep & Scale）
- <有实证 Outcome 支撑的打法 + 实测证据>

## 4. 已否决雷区与教训（Kill · 防压缩重踩）
- <已证实无效/高危的做法 + 禁止重踩原因>
```

---

## 1. `ops/ceo/weekly-state.json` 按需复盘账本模板（可选）

仅当老板主动要求做量化目标追踪或周度复盘时启用（默认 `cadence_tier: "paused"`，不绑定任何后台自主推进定时任务）：

```json
{
  "schema_version": "1.0",
  "project": "<project-slug>",
  "goals_confirmed": true,
  "week_id": "W01",
  "start_date": "2026-12-14",
  "end_date": "2026-12-20",
  "timezone": "+08:00",
  "phase": "zero_to_one",
  "cadence_tier": "paused",
  "ops_health": {
    "cron_total": 0,
    "cron_succeeded": 0,
    "cron_failed": 0,
    "automation_zero_faults": true,
    "external_guard_status": "N/A",
    "note": "后台自主推进已关闭，仅按老板消息或主动复盘触发"
  },
  "objectives": [
    {
      "id": "O1",
      "title": "核心业务目标",
      "weight": 0.5,
      "scoring_mode": "key_results",
      "baseline": 0,
      "target": 100,
      "unit": "kr_weighted_pct",
      "key_results": [
        {
          "id": "O1-KR1",
          "title": "7 日真实核心业务转化 >= 1",
          "metric": "core_conversion_7d",
          "weight": 0.6,
          "baseline": 0,
          "target": 1,
          "current": 0,
          "unit": "单",
          "evidence": "填入一手实测统计口径与采样日期"
        },
        {
          "id": "O1-KR2",
          "title": "7 日高意向互动 >= 5",
          "metric": "high_intent_7d",
          "weight": 0.4,
          "baseline": 0,
          "target": 5,
          "current": 0,
          "unit": "次",
          "evidence": "填入一手实测统计口径与采样日期"
        }
      ],
      "stagnation_tracker": {
        "strategy_name": "当前主攻策略名",
        "started_at": "2026-12-14T12:00:00+08:00",
        "last_delta_at": "2026-12-14T12:00:00+08:00",
        "observation_window_hours": 48,
        "delta_in_window": 0,
        "pivot_plan": "若无进展时拟切换的高杠杆备选假设"
      }
    },
    {
      "id": "O2",
      "title": "交付质量与线上稳定性",
      "weight": 0.5,
      "scoring_mode": "key_results",
      "baseline": 0,
      "target": 100,
      "unit": "kr_weighted_pct",
      "key_results": [
        {
          "id": "O2-KR1",
          "title": "核心线上故障清零（2 → 0）",
          "metric": "prod_errors_count",
          "weight": 1.0,
          "baseline": 2,
          "target": 0,
          "current": 0,
          "unit": "项故障",
          "evidence": "Fresh Eyes 独立验真全绿"
        }
      ]
    }
  ],
  "history": []
}
```

> **按需目标校验约定**：`~/.t3/project-proactive-controls.json` 与 `ceo_progress_calc.py` 默认 `proactive_enabled: false`（兼容顶层 `default_proactive_enabled`，默认 `false`，输出 `recommended_cadence: "paused"`、`should_proactively_wake: false`、`should_proactively_ask_goals: false`），平时**绝不自动催问**。仅当老板主动要求复盘或定目标、且检测到本周尚未设定目标时，才主动附上可拍板量化建议草案与 1–2 个侧重方向供老板拍板。

---

## 2. `ops/ceo/weekly-ledger.md` 按需复盘归档模板（可选）

```markdown
# <项目名> 按需复盘与完成率台账

> 内部资产，严禁发布至公开构建产物。每次复盘仅追加，不删除历史记录。

## WXX（YYYY-MM-DD ~ YYYY-MM-DD）
- **周加权总完成率**：`XX.XX%`（时间进度 `XX.XX%`，偏差 `+/-X.XX%`）
- **核算摘要**：（粘贴 `ceo_progress_calc.py --format markdown` 输出）
- **偏差根因与关键动作**：...
- **下阶段量化目标建议草案**（供老板拍板或微调）：
  1. `O1`（权重 `XX%`）：...
  2. `O2`（权重 `XX%`）：...
```

---

## 3. `ops/ceo/self-evolution-log.md` 按需策略复盘模板（可选）

```markdown
# <项目名> 策略复盘日志（Self-Evolution Log）

> 内部资产，严禁发布至公开构建产物。复盘时对关键策略下达三选一判决：**加码保留（Keep & Scale） / 淘汰停用（Kill） / 升级换招（Upgrade）**。

## WXX（YYYY-MM-DD ~ YYYY-MM-DD）复盘
- **核心假设（Hypothesis）**：...
- **一手实测证据（Evidence）**：...（必须引用真实统计/日志字段，禁止把上线或派发当完成）
- **策略判决**：
  - ✅ **加码保留（Keep & Scale）**：...
  - ❌ **淘汰停用（Kill）**：...
  - 🔄 **升级换招（Upgrade）**：...
- **规则固化与跨项目反哺**：已写入真相板 / 项目规范 / 已按 `xingtu-ops` 回写通用避坑候选池
```

---

## 4. 定时禁令与派发沟通心法

1. **严禁擅自创建主控推进类定时任务**：
   - 不再配置任何「每周自动汇报/催问周目标」「自适应脉冲唤醒」类 `schedule_task`；
   - 主控仅在老板发消息下达任务、或老板主动要求复盘/定目标时运作。
2. **老板主动要求定目标时的沟通要点（按需自组表达，不套模板）**：
   - 若本周尚未设定目标，直接讲清三件事：① 指出当前自然周尚未设定目标；② 给出经只读/摸底后的 1 份可直接拍板的本周量化目标建议草案（核心指标、权重与验收标准）；③ 提供 1–2 个可选侧重方向，老板拍板后由执行容器落盘。
3. **派发与协同心法（Claude 主线程水准，不设机械行规）**：
   - **真大脑看真数 + 反懒惰转发 + Fresh Eyes**：CEO 必须有自己的大脑，以目标为导向、以结果为导向——派发前先综合提炼出**自包含派发规格**（精确路径、约束与验收），关键交付启用独立新鲜视角验真；复盘、验真与调策略前主动 `t3_thread_read` 查阅执行层实测产出并只读审阅 `ops/ceo/truth-board.md` / 复盘数据；
   - **默认全权自主 + 双入口自然融合**：派发默认自带全权授权（不花钱、不做重大决策、非不可逆高危直接跑，含操作网页/浏览器、查后台、调试与常规部署发布，无需请示或二次确认）；仅明确串行续派才标 `[接力回执：relay]`。需主控介入的重大阻塞标明 `【阻塞上报｜需主控介入】` 或 `[BLOCKED_NEED_CEO]`，通过本宿主已授权的介入事件处理。子 Agent 非危险请示由大衍当场自主放行不转抛老板。要花钱、重大决策或强交互（税务、扫码、细调验收）附直达链接，大衍不当笨拙传话筒。
   - **派发与交付 FAQ**　按下一步谁能决定分工。派发成功给每项任务号、真实业务专线的任务直达链接及跟进位置，派发失败明说，随后立即结束主控轮次。多线也不等待、不轮询、不设定时器、不让代理代等。专线负责到底，用户在执行会话直聊、补信息和验收，普通完成静默（单棒零回调），执行层更新共享文档中的经验和证据。仅主控决策、依赖协调或下一棒、重大阻塞、用户明确要汇总时预先写清触发条件。仅用当前宿主真实且获授权的异步事件或显式单次请求，不跨宿主、不双发。按委托、线程、轮次和事件核对，去重防循环，一次简报附链接，区分失败、待验和已验真。无通道先说明不能保证离线通知，待决事项、证据和链接留在执行会话及共享记录，下次用户找主控时按需查证接续。
