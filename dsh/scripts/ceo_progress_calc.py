#!/usr/bin/env python3
"""Executive CEO RSI Progress, Weighted Completion-Rate & Adaptive Cadence Calculator.

Zero-dependency Python 3 CLI bundled with `dsh-main-control` (`scripts/ceo_progress_calc.py`).
Reads a project's internal ledger `ops/ceo/weekly-state.json`, computes:
  - per-KR and per-objective completion rates (%) supporting higher-is-better,
    lower-is-better, and zero-regression invariant (baseline == target) metrics;
  - overall `weighted_completion_rate`, `elapsed_week_ratio`, and `schedule_delta`;
  - per-objective stagnation circuit-breaker status (`completed` / `healthy` /
    `observing` / `tripped`) against the configured 24–48h observation window;
  - recommended adaptive wakeup cadence tier (`sprint` / `cruise` / `autopilot`).

Usage:
  python3 ~/.dsh/skills/dsh-main-control/scripts/ceo_progress_calc.py \
    --state ops/ceo/weekly-state.json --strict --format both
  python3 ~/.dsh/skills/dsh-main-control/scripts/ceo_progress_calc.py \
    --state ops/ceo/weekly-state.json --strict --finalize-week --write-back
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any


CADENCE_LABELS = {
    "sprint": "Sprint（冲刺档 · 每日 2 次主动唤醒）",
    "cruise": "Cruise（稳态档 · 每日 1 次或隔日唤醒）",
    "autopilot": "Autopilot（巡航档 · 每周 1–2 次轻巡检）",
}


def parse_tz_offset(tz_str: str) -> timezone:
    """Parse an ISO timezone offset like '+08:00', '-05:00', or 'Z'."""
    s = (tz_str or "+08:00").strip()
    if s.upper() == "Z":
        return timezone.utc
    sign = 1
    if s.startswith("+"):
        s = s[1:]
    elif s.startswith("-"):
        sign = -1
        s = s[1:]
    parts = s.split(":")
    hours = int(parts[0])
    minutes = int(parts[1]) if len(parts) > 1 else 0
    return timezone(timedelta(hours=sign * hours, minutes=sign * minutes))


def parse_iso_datetime(value: str, default_tz: timezone) -> datetime:
    """Parse an ISO-8601 datetime string into a timezone-aware datetime."""
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(default_tz)


def calc_metric_rate(
    baseline: float,
    target: float,
    current: float,
    allow_overachievement: bool = False,
) -> float:
    """Compute percentage completion from baseline -> target given current.

    Supports higher-is-better (target > baseline), lower-is-better
    (target < baseline), and invariant checks (target == baseline).
    """
    denom = target - baseline
    if abs(denom) < 1e-12:
        raw = 100.0 if abs(current - target) < 1e-12 else 0.0
    else:
        raw = ((current - baseline) / denom) * 100.0
    if raw < 0.0:
        raw = 0.0
    if not allow_overachievement and raw > 100.0:
        raw = 100.0
    return round(raw, 2)


def compute_elapsed_week_ratio(
    start_date_str: str,
    end_date_str: str,
    as_of_dt: datetime,
    tz: timezone,
) -> float:
    """Compute elapsed percentage of [start_date 00:00, end_date+1d 00:00)."""
    start_d = date.fromisoformat(start_date_str)
    end_d = date.fromisoformat(end_date_str)
    start_dt = datetime(start_d.year, start_d.month, start_d.day, 0, 0, 0, tzinfo=tz)
    end_exclusive_dt = (
        datetime(end_d.year, end_d.month, end_d.day, 0, 0, 0, tzinfo=tz)
        + timedelta(days=1)
    )
    total_seconds = (end_exclusive_dt - start_dt).total_seconds()
    if total_seconds <= 0:
        return 100.0
    elapsed_seconds = (as_of_dt - start_dt).total_seconds()
    ratio = (elapsed_seconds / total_seconds) * 100.0
    ratio = max(0.0, min(100.0, ratio))
    return round(ratio, 2)


def evaluate_stagnation(
    obj: dict[str, Any],
    obj_rate: float,
    as_of_dt: datetime,
    tz: timezone,
) -> dict[str, Any]:
    """Evaluate stagnation timer and circuit-breaker status for an objective."""
    tracker = dict(obj.get("stagnation_tracker") or {})
    obs_window = float(tracker.get("observation_window_hours", 48))
    delta_in_window = float(tracker.get("delta_in_window", 0))
    last_delta_raw = tracker.get("last_delta_at") or tracker.get("started_at")

    if obj_rate >= 100.0:
        stagnation_hours = 0.0
        status = "completed"
    elif delta_in_window > 0:
        stagnation_hours = 0.0
        status = "healthy"
    else:
        if last_delta_raw:
            last_dt = parse_iso_datetime(str(last_delta_raw), tz)
            stagnation_hours = round(
                max(0.0, (as_of_dt - last_dt).total_seconds() / 3600.0), 2
            )
        else:
            stagnation_hours = round(float(tracker.get("stagnation_hours", 0.0)), 2)
        status = "tripped" if stagnation_hours >= obs_window else "observing"

    tracker["observation_window_hours"] = obs_window
    tracker["delta_in_window"] = delta_in_window
    tracker["stagnation_hours"] = stagnation_hours
    tracker["breaker_status"] = status
    return tracker


def recommend_cadence_tier(
    state: dict[str, Any],
    weighted_completion_rate: float,
    schedule_delta: float,
    finalize_week: bool = False,
    stagnation_tripped_count: int = 0,
) -> tuple[str, list[str]]:
    """Determine recommended cadence_tier ('sprint' / 'cruise' / 'autopilot')."""
    phase = str(state.get("phase", "zero_to_one")).strip().lower()
    ops_health = state.get("ops_health") or {}
    cron_failed = int(ops_health.get("cron_failed", 0))
    automation_zero_faults = bool(
        ops_health.get("automation_zero_faults", cron_failed == 0)
    )

    sprint_reasons: list[str] = []
    if phase == "zero_to_one":
        sprint_reasons.append(
            "phase=zero_to_one（0→1 破零期，需高频冲刺突破核心北极星）"
        )
    if schedule_delta < -15.0:
        sprint_reasons.append(
            f"schedule_delta={schedule_delta:+.2f}% < -15.00%（进度显著落后于周时间进度）"
        )
    if cron_failed > 0:
        sprint_reasons.append(f"cron_failed={cron_failed} > 0（存在失败定时任务）")

    if sprint_reasons:
        return "sprint", sprint_reasons

    # Check Autopilot eligibility: 2 consecutive weeks >= 85%, zero faults, and no active stagnation breaker
    history = list(state.get("history") or [])
    streak_entries = list(history)
    if finalize_week:
        streak_entries.append(
            {
                "week_id": state.get("week_id", "current"),
                "weighted_completion_rate": weighted_completion_rate,
                "cron_failed": cron_failed,
                "automation_zero_faults": automation_zero_faults,
            }
        )

    qualifies_autopilot = False
    if (
        stagnation_tripped_count == 0
        and automation_zero_faults
        and cron_failed == 0
        and len(streak_entries) >= 2
    ):
        last_two = streak_entries[-2:]
        if all(
            float(w.get("weighted_completion_rate", 0.0)) >= 85.0
            and int(w.get("cron_failed", 0)) == 0
            and bool(
                w.get("automation_zero_faults", int(w.get("cron_failed", 0)) == 0)
            )
            for w in last_two
        ):
            qualifies_autopilot = True

    if qualifies_autopilot:
        w_ids = ", ".join(str(w.get("week_id", "?")) for w in streak_entries[-2:])
        return "autopilot", [
            f"连续 2 周（{w_ids}）完成率 >= 85%、全自动链路零故障且无停滞熔断告警"
        ]

    cruise_reasons = [
        f"核心漏斗已破零（phase={phase}）、进度偏差 {schedule_delta:+.2f}% 在阈值内且 cron_failed=0"
    ]
    if stagnation_tripped_count > 0:
        cruise_reasons.append(
            f"存在 {stagnation_tripped_count} 项停滞熔断告警，暂不降级至 autopilot"
        )
    return "cruise", cruise_reasons


def format_num(val: Any) -> str:
    """Format int/float cleanly without trailing .0 noise."""
    if isinstance(val, bool):
        return str(val)
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if abs(val - round(val)) < 1e-9:
            return str(int(round(val)))
        return f"{val:.2f}".rstrip("0").rstrip(".")
    return str(val)


def evaluate_state(
    state: dict[str, Any],
    as_of_override: str | None = None,
    allow_overachievement: bool = False,
    finalize_week: bool = False,
    strict: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """Evaluate weekly-state.json and return (computed_result, warnings)."""
    warnings: list[str] = []
    tz = parse_tz_offset(str(state.get("timezone", "+08:00")))
    if as_of_override:
        as_of_dt = parse_iso_datetime(as_of_override, tz)
    else:
        as_of_dt = datetime.now(tz)

    objectives = state.get("objectives") or []
    if not objectives:
        raise ValueError("weekly-state.json has no objectives.")

    obj_weight_sum = sum(float(o.get("weight", 0.0)) for o in objectives)
    if abs(obj_weight_sum - 1.0) > 1e-3:
        msg = f"Objective weights sum to {obj_weight_sum:.4f}, expected 1.0000."
        if strict:
            raise ValueError(msg)
        warnings.append(msg)

    computed_objectives: list[dict[str, Any]] = []
    stagnation_tripped: list[dict[str, Any]] = []
    weighted_sum = 0.0

    for obj in objectives:
        oid = str(obj.get("id", "?"))
        weight = float(obj.get("weight", 0.0))
        krs = obj.get("key_results") or []
        computed_krs: list[dict[str, Any]] = []

        if krs:
            kr_weight_sum = sum(float(kr.get("weight", 0.0)) for kr in krs)
            if abs(kr_weight_sum - 1.0) > 1e-3:
                msg = f"{oid} key_results weights sum to {kr_weight_sum:.4f}, expected 1.0000."
                if strict:
                    raise ValueError(msg)
                warnings.append(msg)

            kr_weighted_acc = 0.0
            for kr in krs:
                kr_w = float(kr.get("weight", 0.0))
                kr_base = float(kr.get("baseline", 0.0))
                kr_target = float(kr.get("target", 1.0))
                kr_curr = float(kr.get("current", 0.0))
                kr_rate = calc_metric_rate(
                    kr_base,
                    kr_target,
                    kr_curr,
                    allow_overachievement=allow_overachievement,
                )
                kr_weighted_acc += kr_w * kr_rate
                kr_copy = dict(kr)
                kr_copy["completion_rate"] = kr_rate
                computed_krs.append(kr_copy)

            obj_rate = (
                round(kr_weighted_acc / kr_weight_sum, 2)
                if kr_weight_sum > 0
                else 0.0
            )
            obj_baseline = float(obj.get("baseline", 0.0))
            obj_target = float(obj.get("target", 100.0))
            if (
                obj.get("scoring_mode", "key_results") == "key_results"
                and abs(obj_target - 100.0) < 1e-9
                and abs(obj_baseline) < 1e-9
            ):
                obj_current = obj_rate
            else:
                obj_current = float(obj.get("current", obj_rate))
        else:
            obj_baseline = float(obj.get("baseline", 0.0))
            obj_target = float(obj.get("target", 100.0))
            obj_current = float(obj.get("current", 0.0))
            obj_rate = calc_metric_rate(
                obj_baseline,
                obj_target,
                obj_current,
                allow_overachievement=allow_overachievement,
            )

        contribution = round(weight * obj_rate, 2)
        weighted_sum += weight * obj_rate
        tracker = evaluate_stagnation(obj, obj_rate, as_of_dt, tz)
        if tracker["breaker_status"] == "tripped":
            stagnation_tripped.append(
                {
                    "objective_id": oid,
                    "title": obj.get("title", ""),
                    "strategy_name": tracker.get("strategy_name", ""),
                    "stagnation_hours": tracker["stagnation_hours"],
                    "observation_window_hours": tracker["observation_window_hours"],
                    "pivot_plan": tracker.get("pivot_plan", ""),
                }
            )

        obj_copy = dict(obj)
        obj_copy["baseline"] = obj_baseline
        obj_copy["target"] = obj_target
        obj_copy["current"] = obj_current
        obj_copy["completion_rate"] = obj_rate
        obj_copy["weighted_contribution"] = contribution
        if computed_krs:
            obj_copy["key_results"] = computed_krs
        obj_copy["stagnation_tracker"] = tracker
        computed_objectives.append(obj_copy)

    weighted_completion_rate = round(
        weighted_sum / obj_weight_sum if obj_weight_sum > 0 else 0.0, 2
    )
    elapsed_week_ratio = compute_elapsed_week_ratio(
        str(state["start_date"]), str(state["end_date"]), as_of_dt, tz
    )
    schedule_delta = round(weighted_completion_rate - elapsed_week_ratio, 2)
    rec_tier, tier_reasons = recommend_cadence_tier(
        state,
        weighted_completion_rate,
        schedule_delta,
        finalize_week=finalize_week,
        stagnation_tripped_count=len(stagnation_tripped),
    )

    summary = {
        "as_of": as_of_dt.isoformat(timespec="seconds"),
        "project": state.get("project", ""),
        "week_id": state.get("week_id", ""),
        "period": f"{state.get('start_date', '')} ~ {state.get('end_date', '')}",
        "phase": state.get("phase", ""),
        "current_cadence_tier": state.get("cadence_tier", ""),
        "recommended_cadence_tier": rec_tier,
        "cadence_change_needed": rec_tier != state.get("cadence_tier", ""),
        "tier_reasons": tier_reasons,
        "weighted_completion_rate": weighted_completion_rate,
        "elapsed_week_ratio": elapsed_week_ratio,
        "schedule_delta": schedule_delta,
        "ops_health": state.get("ops_health") or {},
        "stagnation_breakers_tripped": stagnation_tripped,
        "warnings": warnings,
    }

    result = dict(state)
    result["updated_at"] = as_of_dt.isoformat(timespec="seconds")
    result["objectives"] = computed_objectives
    result["summary"] = summary
    return result, warnings


def render_markdown(result: dict[str, Any]) -> str:
    """Render a clean GitHub-flavored Markdown progress & cadence report."""
    s = result["summary"]
    ops = s.get("ops_health") or {}
    cur_tier = str(s.get("current_cadence_tier", ""))
    rec_tier = str(s.get("recommended_cadence_tier", ""))
    cur_label = CADENCE_LABELS.get(cur_tier, cur_tier)
    rec_label = CADENCE_LABELS.get(rec_tier, rec_tier)
    guard_status = ops.get("external_guard_status", ops.get("ecs_watchdog_status", "N/A"))

    lines: list[str] = []
    lines.append(f"### {s['week_id']}（{s['period']}）目标进度与完成率实时核算")
    lines.append("")
    lines.append(f"- **核算时间**：`{s['as_of']}`")
    lines.append(
        f"- **周加权总完成率（`weighted_completion_rate`）**：**`{s['weighted_completion_rate']:.2f}%`**"
        f" ｜ **周时间进度（`elapsed_week_ratio`）**：`{s['elapsed_week_ratio']:.2f}%`"
        f" ｜ **进度偏差（`schedule_delta`）**：**`{s['schedule_delta']:+.2f}%`**"
    )
    lines.append(
        f"- **当前接入档位**：`{cur_label}` ｜ **系统推荐档位**：**`{rec_label}`**"
        + ("（⚠️ 建议调档）" if s.get("cadence_change_needed") else "（✅ 档位匹配）")
    )
    lines.append(f"- **调档依据**：{'；'.join(s.get('tier_reasons') or ['无'])}")
    lines.append(
        f"- **自动化定时健康度**：成功 `{ops.get('cron_succeeded', '?')}/{ops.get('cron_total', '?')}`"
        f" · 失败 `{ops.get('cron_failed', '?')}` · 云端/外置 24×7 守护：`{guard_status}`"
    )
    lines.append("")
    lines.append(
        "| 目标编号 | 周目标 | 权重 | 基线 | 目标值 | 当前值 | 实时完成率 | 加权贡献 | 停滞熔断状态 |"
    )
    lines.append(
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |"
    )
    for obj in result["objectives"]:
        w_pct = float(obj["weight"]) * 100.0
        st = obj.get("stagnation_tracker") or {}
        st_status = st.get("breaker_status", "observing")
        st_hrs = float(st.get("stagnation_hours", 0.0))
        st_win = float(st.get("observation_window_hours", 48.0))
        if st_status == "tripped":
            st_text = f"🔴 熔断（{format_num(st_hrs)}h/{format_num(st_win)}h 零增量）"
        elif st_status == "healthy":
            st_text = "🟢 推进正常"
        elif st_status == "completed":
            st_text = "✅ 已达成"
        else:
            st_text = f"🟡 观察中（{format_num(st_hrs)}h/{format_num(st_win)}h）"

        lines.append(
            f"| **`{obj['id']}`** | {obj['title']} | `{w_pct:.0f}%` "
            f"| `{format_num(obj['baseline'])}` | `{format_num(obj['target'])}` "
            f"| `{format_num(obj['current'])}` | **`{obj['completion_rate']:.2f}%`** "
            f"| `{obj['weighted_contribution']:.2f}%` | {st_text} |"
        )

    lines.append(
        f"| **合计** | **周加权总完成率** | **`100%`** | `0` | `100` "
        f"| **`{s['weighted_completion_rate']:.2f}`** | **`{s['weighted_completion_rate']:.2f}%`** "
        f"| **`{s['weighted_completion_rate']:.2f}%`** | 进度差 `{s['schedule_delta']:+.2f}%` |"
    )

    has_krs = any(obj.get("key_results") for obj in result["objectives"])
    if has_krs:
        lines.append("")
        lines.append("#### 分项关键结果（KR）精确基线 / 目标 / 当前值明细")
        lines.append("")
        lines.append(
            "| KR 编号 | 目标内权重 | 量化指标说明 | 基线 | 目标 | 当前 | 完成率 | 实测证据 |"
        )
        lines.append("| :--- | ---: | :--- | ---: | ---: | ---: | ---: | :--- |")
        for obj in result["objectives"]:
            for kr in obj.get("key_results") or []:
                kr_w = float(kr["weight"]) * 100.0
                unit = f" {kr['unit']}" if kr.get("unit") else ""
                lines.append(
                    f"| `{kr['id']}` | `{kr_w:.0f}%` | {kr['title']} "
                    f"| `{format_num(kr['baseline'])}{unit}` | `{format_num(kr['target'])}{unit}` "
                    f"| `{format_num(kr['current'])}{unit}` | **`{kr['completion_rate']:.2f}%`** "
                    f"| {kr.get('evidence', '—')} |"
                )

    tripped = s.get("stagnation_breakers_tripped") or []
    if tripped:
        lines.append("")
        lines.append("#### ⚠️ 停滞熔断告警（必须立即升维换招，禁止低水平重复）")
        for item in tripped:
            lines.append(
                f"- **`{item['objective_id']}` {item['title']}**：策略「{item['strategy_name']}」已停滞 "
                f"`{format_num(item['stagnation_hours'])}h`（窗口 `{format_num(item['observation_window_hours'])}h`），"
                f"建议换招：{item['pivot_plan']}"
            )

    if s.get("warnings"):
        lines.append("")
        lines.append("#### 校验提示")
        for w in s["warnings"]:
            lines.append(f"- ⚠️ {w}")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compute Executive CEO RSI objective completion rates and adaptive wakeup cadence."
    )
    parser.add_argument(
        "--state",
        default="ops/ceo/weekly-state.json",
        help="Path to weekly-state.json (default: ops/ceo/weekly-state.json).",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Override evaluation ISO timestamp (e.g. 2026-12-14T13:15:00+08:00).",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json", "both"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    parser.add_argument(
        "--write-back",
        action="store_true",
        help="Write recomputed completion_rate and summary back into the state JSON file.",
    )
    parser.add_argument(
        "--finalize-week",
        action="store_true",
        help="Include current week in the 2-week Autopilot streak evaluation (for weekly closeout).",
    )
    parser.add_argument(
        "--allow-overachievement",
        action="store_true",
        help="Allow completion rates above 100%% instead of clamping at 100%%.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail with non-zero exit code if weights do not sum to 1.0.",
    )
    args = parser.parse_args()

    state_path = Path(args.state)
    if not state_path.exists():
        print(f"ERROR: State file not found: {state_path}", file=sys.stderr)
        return 2

    try:
        raw_state = json.loads(state_path.read_text(encoding="utf-8"))
        result, _warnings = evaluate_state(
            raw_state,
            as_of_override=args.as_of,
            allow_overachievement=args.allow_overachievement,
            finalize_week=args.finalize_week,
            strict=args.strict,
        )
    except Exception as exc:
        print(f"ERROR: Failed to evaluate {state_path}: {exc}", file=sys.stderr)
        return 1

    if args.write_back:
        tmp_path = state_path.with_suffix(state_path.suffix + ".tmp")
        tmp_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp_path.replace(state_path)

    if args.format in ("markdown", "both"):
        print(render_markdown(result))
    if args.format == "both":
        print("\n---\n")
    if args.format in ("json", "both"):
        print(json.dumps(result["summary"], ensure_ascii=False, indent=2))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
