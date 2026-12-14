# 执行 CEO 结构化账本与定时派发模板（`ops/ceo/`）

> **注意**：`ops/ceo/` 全部文件仅由**项目运维/汇报执行容器**维护（主控不亲自写账本），且**严禁进入任何公开构建或部署产物（如 `dist/`、`public/`）**。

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
你现在是本项目主控，严禁亲自查源码、改账本或跑脚本。请按以下步骤执行：
0. 前置检查 `~/.t3/project-proactive-controls.json` 中本项目 `realpath(project_root)` 的 `proactive_enabled` 状态：若显式为 `false`，立即静默跳过本轮主动周检与催问，不唤醒任何执行容器、不发送通知；
1. 若主动推进开启（默认 `true`），调用 t3_thread_list 与 list_scheduled_tasks 做全量容器与定时巡检；
2. 派发本项目运维/汇报持久执行容器完成：汇总近 7 天真实核心业务指标、更新 ops/ceo/weekly-state.json、运行 `python3 ~/.dsh/skills/dsh-main-control/scripts/ceo_progress_calc.py --state ops/ceo/weekly-state.json --strict --finalize-week --write-back --format both`、追加归档 weekly-ledger.md 与 self-evolution-log.md，并起草下周默认即刻生效 OKR 草案与 1-2 个主人共创选项（若脚本返回 `should_proactively_ask_goals=true` 表明本周尚无有效目标，须立即附可拍板量化目标建议草案与 1-2 个侧重方向主动向主人询问确认，严禁按 0% 空转）；
3. 根据核算返回的 recommended_cadence_tier 检查是否需要通过 schedule_task 调整下周主动唤醒脉冲频率；
4. 按 3 行极简话术交代本次周报派发链接（区分派发启动与最终完成；单棒零回调，不复述细纲、不播报无关容器进度），不轮询等待。
```

### 4.2 自适应主动唤醒脉冲（如冲刺档 `14:30` / `19:30`）
```text
[执行CEO自适应主动唤醒脉冲 | 遵循 dsh-main-control]
你现在是本项目主控，严禁亲自改代码或跑测试。请执行一次轻量巡检与推进：
0. 前置检查 `~/.t3/project-proactive-controls.json` 中本项目 `realpath(project_root)` 的 `proactive_enabled`：若显式为 `false`，立即静默跳过本轮脉冲，不唤醒任何执行容器、不主动催问周目标、不发通知；
1. 若主动推进开启（默认 `true`），调用 t3_thread_list 与 list_scheduled_tasks 核查全部执行容器与定时状态；
2. 若目标业务域容器正处于 running，绝不打断（跳过或仅对紧要补丁用 mode="queue"）；
3. 检查是否有本周目标缺失/滞后（若运维容器核算返回 `should_proactively_ask_goals=true`，先由执行容器只读摸底现状/上周结转，再由大衍主动向主人询问本周目标并附 1 份可拍板量化建议草案 + 1-2 个可选侧重方向，绝不静默按 0% 空转）、失败定时任务或满 24-48h 零增量停滞熔断项，按持久业务域且写域隔离原则派发最高杠杆推进任务（普通单棒默认零回调 `terminal`，仅明确多棒串行或需主控续策时才显式加 `[接力回执：relay]`）；
4. 后台自动续派默认静默推进、低频冒泡：仅在需主人拍板、撞墙求助、每周总复盘或本周无目标询问时主动开口，严禁刷屏播报过程。
```

### 4.4 主控 3 行极简派发回复模板（主动推进但不啰嗦）
```text
已派发至 [<项目名> ｜ <业务域>](t3-thread://...)（`T-YYMMDD-NN`）：<一句话直接目标>。
派发已启动；完成后直接点上方容器链接或到看板「最近交付」查看产物，不回扰主控。
（可选第 3 行：仅当存在缺信息或需主人拍板的风险红线时补 1 句；无则省略，严格 2 行收尾。）
```

> **严禁反模式**：① 长篇复述用户刚讲过的 1/2/3/4 需求细纲；② 附带「另外还有 N 个容器正在高速推进中」等过程播报废话；③ 对单棒闭环任务写「完成后回调主控 / 拿到链接发我转告用户」。

### 4.3 本周尚未设定目标时：主动询问并附建议的话术结构
```text
检测到本项目当前自然周（YYYY-WXX，YYYY-MM-DD ~ YYYY-MM-DD）尚未设定有效周目标（原因：<文件缺失 / 上周结转未建新周 / goals 为空或未确认>）。

基于项目当前阶段与既有实测进展（由执行容器只读摸底），为你草拟了 1 份可直接拍板的本周量化目标建议草案：
1. O1（权重 60%）：<核心业务目标与量化指标，如基线 X → 目标 Y；验收标准：一手可复核数据口径>
2. O2（权重 40%）：<关键阻塞/稳定性目标与量化指标；验收标准：...>

可选侧重方向（你只需回复「按草案走」或一句话指定调整）：
- 方向 A（默认推荐）：<偏重 0→1 破零 / 核心转化冲刺>
- 方向 B：<偏重工程稳定 / 债务清零 / 渠道扩张>

确认后我将派发执行容器落盘至 ops/ceo/weekly-state.json 与 ops/ceo/weekly-ledger.md 并按目标推进。
```
