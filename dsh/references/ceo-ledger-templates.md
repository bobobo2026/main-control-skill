# 执行 CEO 结构化账本与定时派发模板（`ops/ceo/`）

> **注意**：`ops/ceo/` 全部文件仅由**项目运维/汇报执行容器**维护（主控不亲自写账本），且**严禁进入任何公开构建或部署产物（如 `dist/`、`public/`）**。

---

## 1. `ops/ceo/weekly-state.json` 起步模板

```json
{
  "schema_version": "1.0",
  "project": "<project-slug>",
  "owner_coplanning_mode": "default_active_hot_revisable",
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
1. 调用 t3_thread_list 与 list_scheduled_tasks 做全量容器与定时巡检；
2. 派发本项目运维/汇报持久执行容器完成：汇总近 7 天真实核心业务指标、更新 ops/ceo/weekly-state.json、运行 `python3 ~/.dsh/skills/dsh-main-control/scripts/ceo_progress_calc.py --state ops/ceo/weekly-state.json --strict --finalize-week --write-back --format both`、追加归档 weekly-ledger.md 与 self-evolution-log.md，并起草下周默认即刻生效 OKR 草案与 1-2 个主人共创选项；
3. 根据核算返回的 recommended_cadence_tier 检查是否需要通过 schedule_task 调整下周主动唤醒脉冲频率；
4. 向主人交代本次周报派发链接（区分派发启动与最终完成），不轮询等待。
```

### 4.2 自适应主动唤醒脉冲（如冲刺档 `14:30` / `19:30`）
```text
[执行CEO自适应主动唤醒脉冲 | 遵循 dsh-main-control]
你现在是本项目主控，严禁亲自改代码或跑测试。请执行一次轻量巡检与推进：
1. 调用 t3_thread_list 与 list_scheduled_tasks 核查全部执行容器与定时状态；
2. 若目标业务域容器正处于 running，绝不打断（跳过或仅对紧要补丁用 mode="queue"）；
3. 检查是否有失败定时任务或满 24-48h 零增量停滞熔断项，按持久业务域且写域隔离原则派发最高杠杆推进任务；
4. 若仅常规推进且无重大突破/异常/需主人拍板项，保持静默不向外部渠道刷屏。
```
