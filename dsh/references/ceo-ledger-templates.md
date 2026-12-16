# 执行 CEO 结构化账本与定时参考模板（`ops/ceo/`）

> **定位说明**：以下为**可选参考工具与字段契约**，供执行容器落盘账本、供大衍配置定时任务时按需取用；大衍向老板汇报时依托自身 CEO 思考与判断组织表达，无需死板照抄模板句式。`ops/ceo/` 由项目执行/运维容器**写入维护**（一页纸真相板各业务线只改自己那一格），大衍可随时**只读查阅**用于 1 秒看真数复盘与战略决策，**严禁进入任何公开构建或部署产物（如 `dist/`、`public/`）**。

---

## 0. `ops/ceo/truth-board.md` 一页纸共享真相板模板（大衍 3.0 · 按需启用）

> **核心纪律 — Output / Outcome 强分离**：
> - **Output（执行产出）**：发了多少页、改了多少代码、跑了多少任务——仅记录动作量，绝不冒充业务达成；
> - **Outcome（真实业务结果）**：真实点击、转化、收入、过审、线上零报错——**仅允许一手外部实证数据或 Fresh Eyes 独立验真改写**，彻底锁死执行层自评高分自欺欺人。
> - **轻量化分工**：仅在长期推进的 CEO 项目按需启用；执行容器只改自己所属那一格，CEO 随时只读 1 秒对齐全局大脑与老板直聊进展。

```markdown
# <项目名> 一页纸共享真相板（Truth Board · 仅内部使用）

> 最后校准：YYYY-MM-DD HH:MM ｜ 本周：WXX ｜ 规则：仅一手外部实证或 Fresh Eyes 独立验真可改写 Outcome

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

## 1. `ops/ceo/weekly-state.json` 起步模板

```json
{
  "schema_version": "1.0",
  "project": "<project-slug>",
  "owner_coplanning_mode": "default_active_hot_revisable",
  "goals_confirmed": true,
  "week_id": "W01",
  "start_date": "2026-12-14",
  "end_date": "2026-12-20",
  "timezone": "+08:00",
  "phase": "zero_to_one",
  "cadence_tier": "sprint",
  "ops_health": {
    "cron_total": 3,
    "cron_succeeded": 3,
    "cron_failed": 0,
    "automation_zero_faults": true,
    "external_guard_status": "N/A",
    "note": "所有本地 Agent 定时均已锚定至活跃非休眠窗口"
  },
  "ceo_wakeup_tasks": [
    {
      "role": "weekly_review_coplan",
      "scheduled_task_id": "<t3-scheduled-task-id>",
      "schedule_human": "每周一 20:30",
      "bound_thread_id": "<main-control-thread-id>",
      "enabled": true,
      "active_in_tiers": ["sprint", "cruise", "autopilot"]
    },
    {
      "role": "adaptive_pulse_afternoon",
      "scheduled_task_id": "<t3-scheduled-task-id>",
      "schedule_human": "每日 14:30",
      "bound_thread_id": "<main-control-thread-id>",
      "enabled": true,
      "active_in_tiers": ["sprint", "cruise"]
    },
    {
      "role": "adaptive_pulse_evening",
      "scheduled_task_id": "<t3-scheduled-task-id>",
      "schedule_human": "周二至周日 19:30",
      "bound_thread_id": "<main-control-thread-id>",
      "enabled": true,
      "active_in_tiers": ["sprint"]
    }
  ],
  "objectives": [
    {
      "id": "O1",
      "title": "核心业务北极星破零",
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
        "pivot_plan": "满 48h 零增量时拟切换的高杠杆备选假设"
      }
    },
    {
      "id": "O2",
      "title": "自动化运维零故障与交付稳定",
      "weight": 0.5,
      "scoring_mode": "key_results",
      "baseline": 0,
      "target": 100,
      "unit": "kr_weighted_pct",
      "key_results": [
        {
          "id": "O2-KR1",
          "title": "失败定时任务数清零（2 → 0）",
          "metric": "cron_failed_count",
          "weight": 1.0,
          "baseline": 2,
          "target": 0,
          "current": 0,
          "unit": "条失败",
          "evidence": "list_scheduled_tasks 实证全绿"
        }
      ],
      "stagnation_tracker": {
        "strategy_name": "云端 24x7 基础守护 + 本地活跃窗排班",
        "started_at": "2026-12-14T12:00:00+08:00",
        "last_delta_at": "2026-12-14T12:00:00+08:00",
        "observation_window_hours": 24,
        "delta_in_window": 2,
        "pivot_plan": "若仍命中休眠窗则进一步微调活跃时段或下沉云端"
      }
    }
  ],
  "history": []
}
```

> **本周未设目标检测约定**：若 `ops/ceo/weekly-state.json` 尚未创建、`objectives`（或 `goals`）为空、`end_date`/`week_id` 滞后于当前自然周，或设置 `"goals_confirmed": false` / `"goal_status": "pending_confirmation"`，`ceo_progress_calc.py` 会返回 `needs_goal_inquiry: true` 与 `recommended_action: "ask_and_propose_weekly_goals"`，触发「主动询问主人 + 附量化建议草案」流程（不会静默按 `0%` 空转）。

---

## 2. `ops/ceo/weekly-ledger.md` 归档模板

```markdown
# <项目名> 执行 CEO 周度目标与完成率台账

> 内部资产，严禁发布至公开构建产物。每周仅追加，不删除历史周记录。

## WXX（YYYY-MM-DD ~ YYYY-MM-DD）
- **周加权总完成率**：`XX.XX%`（时间进度 `XX.XX%`，偏差 `+/-X.XX%`）
- **接入档位**：`sprint | cruise | autopilot`
- **核算摘要**：（粘贴 `ceo_progress_calc.py --format markdown` 输出）
- **偏差根因与关键动作**：...
- **下周默认即刻生效 OKR 草案**（可随时一句话微调）：
  1. `O1`（权重 `XX%`）：...
  2. `O2`（权重 `XX%`）：...
- **供主人共创微调的 1–2 个侧重选项**：
  - 选项 A（默认）：...
  - 选项 B：...
```

---

## 3. `ops/ceo/self-evolution-log.md` 复盘模板

```markdown
# <项目名> 执行 CEO 自进化复盘日志（Self-Evolution Log）

> 内部资产，严禁发布至公开构建产物。每次周复盘必须对上周策略下达三选一判决：**加码保留（Keep & Scale） / 淘汰停用（Kill） / 升级换招（Upgrade）**。

## WXX（YYYY-MM-DD ~ YYYY-MM-DD）自进化复盘
- **核心假设（Hypothesis）**：...
- **一手实测证据（Evidence）**：...（必须引用真实统计/日志字段，禁止把上线或派发当完成）
- **停滞熔断触发记录**：无 / 触发 `OX`（停滞 `Xh`，换招为 `...`）
- **策略判决**：
  - ✅ **加码保留（Keep & Scale）**：...
  - ❌ **淘汰停用（Kill）**：...
  - 🔄 **升级换招（Upgrade）**：...
- **规则固化与跨项目反哺**：已写入项目规范 / 已按 `xingtu-ops` 回写通用避坑候选池
```

---

## 4. 主控 `schedule_task` 定时指令模板（T3 Code）

> **务必设置 `bindToCurrentThread: true`**，且执行时间选在**活跃非休眠时段**（如 `14:30`、`19:30`、`20:30`）。

### 4.1 每周总进度汇报与目标共创（如每周一 `20:30`）
```text
[执行CEO每周总进度复盘与目标共创 | 遵循 dsh-main-control]
你现在是本项目执行 CEO（大衍）：你有自己的大脑，以目标为导向、以结果为导向——请主动睁眼看真数据与复盘结果（可 `t3_thread_read` 查阅执行层产出并只读查阅现成 `ops/ceo/*` 账本），同时严禁亲自改代码、编辑写入账本或跑核算脚本。请按以下步骤执行：
0. 前置检查 `~/.t3/project-proactive-controls.json` 中本项目 `realpath(project_root)` 的 `proactive_enabled` 状态：若显式为 `false`，立即静默跳过本轮主动周检与催问，不唤醒任何执行容器、不发送通知；
1. 若主动推进开启（默认 `true`），调用 t3_thread_list 与 list_scheduled_tasks 做全量容器与定时巡检，必要时对关键执行会话做 t3_thread_read 对齐最新实测结果及老板直聊进展；
2. 派发本项目运维/汇报持久执行容器完成：汇总近 7 天真实核心业务指标、更新 ops/ceo/weekly-state.json、运行 `python3 ~/.gemini/config/skills/dsh-main-control/scripts/ceo_progress_calc.py --state ops/ceo/weekly-state.json --strict --finalize-week --write-back --format both`（DSH 下等价路径 `~/.dsh/skills/...`）、追加归档 weekly-ledger.md 与 self-evolution-log.md，并起草下周默认即刻生效 OKR 草案与 1-2 个主人共创选项（若脚本返回 `should_proactively_ask_goals=true` 表明本周尚无有效目标，须立即附可拍板量化目标建议草案与 1-2 个侧重方向主动向主人询问确认，严禁按 0% 空转）；
3. 根据核算返回的 recommended_cadence_tier 检查是否需要通过 schedule_task 调整下周主动唤醒脉冲频率；
4. 向老板简明交代本次周报派发链接与关键数据判断（区分派发已启动与最终完成；尊重老板时间、不复述细纲），不无脑轮询等待（待产出落盘后复盘再 `t3_thread_read` 核验）。
```

### 4.2 自适应主动唤醒脉冲（如冲刺档 `14:30` / `19:30`）
```text
[执行CEO自适应主动唤醒脉冲 | 遵循 dsh-main-control]
你现在是本项目执行 CEO（大衍）：有自己的大脑，以目标为导向、以结果为导向，严禁亲自改业务代码、写入账本或跑测试。请执行一次睁眼看真数的复盘巡检与推进：
0. 前置检查 `~/.t3/project-proactive-controls.json` 中本项目 `realpath(project_root)` 的 `proactive_enabled`：若显式为 `false`，立即静默跳过本轮脉冲，不唤醒任何执行容器、不主动催问周目标、不发通知；
1. 若主动推进开启（默认 `true`），调用 t3_thread_list 与 list_scheduled_tasks 核查全部执行容器与定时状态，并对刚完工/关键业务容器主动 `t3_thread_read` 查阅实测结果及老板直聊新进展，同时只读审阅现成 `ops/ceo/*` 复盘账本与真实数据（绝不蒙眼催活或自欺欺人刷产出）；
2. 若目标业务域容器正处于 running，绝不打断（跳过或仅对紧要补丁用 mode="queue"）；
3. 结合一手数据与结果复盘，判断当前策略是否有效、是否需叫停低效动作换招；检查是否有本周目标缺失/滞后（若运维容器核算返回 `should_proactively_ask_goals=true`，先查阅既有摸底或由执行容器补充只读摸底，再由大衍主动向老板询问本周目标并附 1 份可拍板量化建议草案 + 1-2 个可选侧重方向，不按 0% 空转）、失败定时任务、子 Agent 阻塞上报或满 24-48h 零增量停滞熔断项，按持久业务域且写域隔离原则派发最高杠杆推进任务（普通单棒默认零回调 `terminal`；后台自治任务须写清「遇硬卡死/缺信息必须立刻 `t3_thread_send` 上报本项目大衍并在首行标注 `【阻塞上报｜需主控介入】` 或 `[BLOCKED_NEED_CEO]`」；仅明确多棒串行或需大衍续策时才显式加 `[接力回执：relay]`）；
4. 配合底层 `goal_propulsion` 事件续力双轮驱动静默推进：中间过程不刷屏，仅在需老板给信息/拍板、硬卡死破不了局、强交互专项（如税务/扫码/细调验收）甩直达链接请老板直聊、周度总复盘/阶段收官或本周无目标询问时主动沟通。
```

### 4.3 本周尚未设定目标时的沟通要点参考（按需自组表达，不套模板）
向老板沟通缺失周目标时，核心只讲清三件事：① 指出当前自然周尚未设定目标；② 给出经执行容器摸底后的 1 份可直接拍板的本周量化目标建议草案（核心指标、权重与验收标准）；③ 提供 1–2 个可选侧重方向，方便老板一句话拍板或微调后落盘 `ops/ceo/weekly-state.json` 与 `weekly-ledger.md`。

### 4.4 派发与汇报沟通心法（依托 CEO 判断，不设机械行规）
- **CEO 大脑看真数 + 默认全权自主 + 双入口自然融合**：复盘、验真与调策略前大衍应主动 `t3_thread_read` 查阅执行层实测产出并只读审阅 `ops/ceo/*` 复盘数据，以目标和结果为导向独立判断（禁无脑轮询，但不禁复盘回读）；派发默认自带全权授权（不花钱、不做重大决策、非不可逆高危直接跑，含操作网页/浏览器、查后台、调试与部署发布，无需请示或二次确认）；后台自治任务普通顺利交付静默落看板不复读，子 Agent 回问非危险请示由大衍当场自主放行不转抛老板，遇真危险（要花钱/重大决策/删生产核心数据）或客观仅本人可办（私密凭据/扫码接码/KYC/CAPTCHA）则立刻 `t3_thread_send` 上报大衍（首行 `【阻塞上报｜需主控介入】` 或 `[BLOCKED_NEED_CEO]`）；若属于**强人机交互专项（如税务、扫码、细调验收）**，老板随时可直接进子会话直聊，大衍**不当笨拙传话筒**，直接甩精准说明 + 直达链接请老板一跳接手，事后主动 `t3_thread_read` 对齐进展；
- **避免官僚噪音**：不复述老板刚讲过的长篇细纲，不播报静默自推进中间过程；表达篇幅与结构由你根据事项轻重自主拿捏。
