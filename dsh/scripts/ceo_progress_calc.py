#!/usr/bin/env python3
"""Executive CEO On-Demand Progress & Weighted Completion-Rate Calculator.

Zero-dependency Python 3 CLI bundled with `dsh-main-control` (`scripts/ceo_progress_calc.py`).
Reads a project's internal ledger `ops/ceo/weekly-state.json`, computes:
  - per-KR and per-objective completion rates (%) supporting higher-is-better,
    lower-is-better, and zero-regression invariant (baseline == target) metrics;
  - overall `weighted_completion_rate`, `elapsed_week_ratio`, and `schedule_delta`;
  - per-objective stagnation indicator (`completed` / `healthy` / `observing` /
    `tripped`) against the configured 24–48h observation window;
  - weekly goal readiness detection (`missing_state_file` / `empty_goals` /
    `stale_week` / `unconfirmed_goals`) for on-demand reviews when the owner
    asks to review progress or set goals;
  - global & per-project proactive propulsion gate (`~/.t3/project-proactive-controls.json`
    or `MAIN_CONTROL_PROACTIVE_CONFIG`): background proactive propulsion is
    **DISABLED by default** (`default_proactive_enabled = false`, fail-closed
    on missing/corrupted config), always emitting `recommended_cadence: "paused"`,
    `recommended_cadence_tier: "paused"`, `should_proactively_wake: false`, and
    `should_proactively_ask_goals: false` while preserving pure on-demand
    progress calculation.

Usage:
  python3 ~/.gemini/config/skills/dsh-main-control/scripts/ceo_progress_calc.py \
    --state ops/ceo/weekly-state.json --strict --format both
  python3 ~/.gemini/config/skills/dsh-main-control/scripts/ceo_progress_calc.py \
    --state ops/ceo/weekly-state.json --strict --finalize-week --write-back
  python3 ~/.gemini/config/skills/dsh-main-control/scripts/ceo_progress_calc.py \
    --state ops/ceo/weekly-state.json --expected-week 2026-W52 --format both
  python3 ~/.gemini/config/skills/dsh-main-control/scripts/ceo_progress_calc.py \
    --state ops/ceo/weekly-state.json --project-root /abs/project --proactive-config ~/.t3/project-proactive-controls.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any


DEFAULT_PROACTIVE_CONFIG_PATH = "~/.t3/project-proactive-controls.json"
PROACTIVE_CONFIG_ENV_VAR = "MAIN_CONTROL_PROACTIVE_CONFIG"
DEFAULT_PROACTIVE_ENABLED = False

CADENCE_LABELS = {
    "sprint": "Sprint（冲刺档 · 仅显式开启自主推进时参考）",
    "cruise": "Cruise（稳态档 · 仅显式开启自主推进时参考）",
    "autopilot": "Autopilot（巡航档 · 仅显式开启自主推进时参考）",
    "pending_goals": "Pending Goals（待确认本周目标 · 仅按需复盘或显式开启时询问）",
    "paused": "Paused（自主推进已关闭 · 纯按需核算模式，禁止自动唤醒与主动催问）",
}

UNCONFIRMED_GOAL_STATUSES = {
    "unset",
    "empty",
    "draft",
    "pending",
    "pending_confirmation",
    "unconfirmed",
    "needs_confirmation",
}

GOAL_STATUS_LABELS = {
    "active": "已设定且生效中",
    "missing_state_file": "缺少本周目标状态文件（ops/ceo/weekly-state.json 不存在）",
    "empty_goals": "本周目标列表为空（objectives/goals 未填写）",
    "stale_week": "账本周次滞后于当前自然周（本周新目标尚未建立）",
    "unconfirmed_goals": "本周目标尚未经主人确认（草案/未确认态）",
}

WEEK_ID_RE = re.compile(r"^(?:(\d{4})-?)?[Ww](\d{1,2})$")


def normalize_project_root(raw_path: str | Path) -> str:
    """Resolve symlinks (realpath) and strip trailing slashes (preserving '/')."""
    expanded = os.path.expanduser(str(raw_path).strip())
    if not expanded:
        return ""
    resolved = os.path.realpath(expanded)
    if resolved != "/":
        resolved = resolved.rstrip("/")
    return resolved


def derive_project_root(state_path: Path, explicit_project_root: str | None = None) -> str:
    """Resolve project_root from --project-root or auto-derive from <root>/ops/ceo/weekly-state.json."""
    if explicit_project_root and explicit_project_root.strip():
        return normalize_project_root(explicit_project_root)
    real_state = Path(os.path.realpath(os.path.expanduser(str(state_path))))
    if (
        real_state.name == "weekly-state.json"
        and real_state.parent.name == "ceo"
        and real_state.parent.parent.name == "ops"
    ):
        return normalize_project_root(real_state.parent.parent.parent)
    return ""


def resolve_proactive_config_path(explicit_config_path: str | None = None) -> Path:
    """Resolve proactive controls JSON path (CLI flag > env var > default ~/.t3 path)."""
    if explicit_config_path and explicit_config_path.strip():
        raw = explicit_config_path.strip()
    else:
        env_val = os.environ.get(PROACTIVE_CONFIG_ENV_VAR, "").strip()
        raw = env_val if env_val else DEFAULT_PROACTIVE_CONFIG_PATH
    return Path(os.path.expanduser(raw))


def load_proactive_control(project_root: str, config_path: Path) -> dict[str, Any]:
    """Read global/per-project proactive toggle with fail-closed default=False."""
    result: dict[str, Any] = {
        "project_root": project_root,
        "proactive_config_path": str(config_path),
        "default_proactive_enabled": DEFAULT_PROACTIVE_ENABLED,
        "proactive_enabled": DEFAULT_PROACTIVE_ENABLED,
        "proactive_source": "default",
        "warnings": [],
    }
    if not config_path.exists():
        return result

    try:
        raw_text = config_path.read_text(encoding="utf-8")
        parsed = json.loads(raw_text)
    except (OSError, json.JSONDecodeError) as exc:
        result["warnings"].append(
            f"Proactive controls config is unreadable/corrupted ({config_path}): {exc}; "
            "safely degrading to proactive_enabled=false (default)."
        )
        return result

    if not isinstance(parsed, dict):
        result["warnings"].append(
            f"Proactive controls config root must be a JSON object ({config_path}); "
            "safely degrading to proactive_enabled=false (default)."
        )
        return result

    raw_default = parsed.get("default_proactive_enabled")
    if raw_default is not None:
        if isinstance(raw_default, bool):
            result["default_proactive_enabled"] = raw_default
            result["proactive_enabled"] = raw_default
            result["proactive_source"] = "default"
        else:
            result["warnings"].append(
                f"Proactive controls config 'default_proactive_enabled' must be a boolean ({config_path}); "
                "safely degrading to proactive_enabled=false (default)."
            )

    projects = parsed.get("projects")
    if projects is None:
        return result
    if not isinstance(projects, dict):
        result["warnings"].append(
            f"Proactive controls config 'projects' must be a JSON object ({config_path}); "
            "safely degrading to proactive_enabled=false (default)."
        )
        return result

    if not project_root:
        return result

    entry = projects.get(project_root)
    if entry is None:
        for raw_key, candidate in projects.items():
            if isinstance(raw_key, str) and normalize_project_root(raw_key) == project_root:
                entry = candidate
                break

    if entry is None:
        return result

    if not isinstance(entry, dict) or not isinstance(entry.get("proactive_enabled"), bool):
        result["warnings"].append(
            f"Proactive controls entry for {project_root} has invalid 'proactive_enabled' value; "
            f"safely degrading to proactive_enabled={str(result['default_proactive_enabled']).lower()} (default)."
        )
        return result

    result["proactive_enabled"] = entry["proactive_enabled"]
    result["proactive_source"] = "explicit"
    return result


def apply_proactive_control(
    result: dict[str, Any],
    control: dict[str, Any],
) -> dict[str, Any]:
    """Attach proactive control fields and suppress wake/inquiry whenever disabled."""
    s = result["summary"]
    proactive_enabled = bool(control["proactive_enabled"])
    proactive_source = str(control["proactive_source"])
    needs_inquiry = bool(s.get("needs_goal_inquiry"))

    s["project_root"] = control["project_root"]
    s["proactive_config_path"] = control["proactive_config_path"]
    s["default_proactive_enabled"] = bool(control.get("default_proactive_enabled", DEFAULT_PROACTIVE_ENABLED))
    s["proactive_enabled"] = proactive_enabled
    s["proactive_source"] = proactive_source
    s["should_proactively_wake"] = proactive_enabled
    s["should_proactively_ask_goals"] = bool(proactive_enabled and needs_inquiry)
    if control.get("warnings"):
        s.setdefault("warnings", []).extend(control["warnings"])

    if not proactive_enabled:
        s["recommended_cadence_tier"] = "paused"
        s["recommended_cadence"] = "paused"
        cur_tier = str(s.get("current_cadence_tier") or "")
        s["cadence_change_needed"] = bool(cur_tier and cur_tier != "paused")
        s["recommended_action"] = "paused_no_proactive_action"
        pause_reason = (
            f"后台自主推进已关闭（proactive_enabled=false, source={proactive_source}）："
            "禁止自动唤醒执行容器与主动催问周目标，仅作为按需进度核算工具在老板主动要求复盘/定目标时使用"
        )
        s["tier_reasons"] = [pause_reason] + list(s.get("tier_reasons") or [])
    else:
        s["recommended_cadence"] = s.get("recommended_cadence_tier", "paused")
    return result


def parse_week_id(raw: str | None) -> tuple[int | None, int | None]:
    """Parse '2026-W51' -> (2026, 51), 'W51' -> (None, 51), else (None, None)."""
    if not raw:
        return None, None
    m = WEEK_ID_RE.match(str(raw).strip())
    if not m:
        return None, None
    year = int(m.group(1)) if m.group(1) else None
    week = int(m.group(2))
    return year, week


def current_calendar_week_info(as_of_dt: datetime) -> dict[str, Any]:
    """Return current ISO week metadata (week id, Monday-Sunday bounds & elapsed ratio)."""
    d = as_of_dt.date()
    iso_year, iso_week, iso_weekday = d.isocalendar()
    monday = d - timedelta(days=iso_weekday - 1)
    sunday = monday + timedelta(days=6)
    elapsed_ratio = compute_elapsed_week_ratio(
        monday.isoformat(), sunday.isoformat(), as_of_dt, as_of_dt.tzinfo or timezone(timedelta(hours=8))
    )
    return {
        "iso_week": f"{iso_year}-W{iso_week:02d}",
        "iso_year": iso_year,
        "iso_week_num": iso_week,
        "start_date": monday.isoformat(),
        "end_date": sunday.isoformat(),
        "period": f"{monday.isoformat()} ~ {sunday.isoformat()}",
        "elapsed_week_ratio": elapsed_ratio,
    }


def build_goal_inquiry_hint(
    goal_status: str,
    week_info: dict[str, Any],
    reasons: list[str],
) -> str:
    """Build actionable guidance when weekly goals are missing/stale/unconfirmed."""
    reason_str = "；".join(reasons) if reasons else GOAL_STATUS_LABELS.get(goal_status, goal_status)
    return (
        f"检测到当前自然周 {week_info['iso_week']}（{week_info['period']}）尚未就位有效目标"
        f"（原因：{reason_str}）。禁止静默按 0% 空转，也禁止只抛空泛提问；"
        "请先由执行容器只读摸底项目当前阶段/上周结转指标，再由大衍（主控）主动向主人询问本周目标，"
        "并同步附上 1 份可拍板的本周量化目标建议草案（含核心指标、合计 100% 权重与验收标准）"
        "+ 1–2 个可选侧重方向；经主人一句话确认或微调后，由执行容器落盘至 ops/ceo/weekly-state.json 与 ops/ceo/weekly-ledger.md。"
    )


def detect_goal_readiness(
    state: dict[str, Any],
    as_of_dt: datetime,
    expected_week: str | None = None,
) -> tuple[bool, str, list[str], list[str]]:
    """Inspect whether weekly goals are present, fresh, and confirmed.

    Returns (goals_ready, primary_goal_status, goal_issues, reasons).
    """
    issues: list[str] = []
    reasons: list[str] = []
    week_info = current_calendar_week_info(as_of_dt)
    as_of_date = as_of_dt.date()

    objectives = state.get("objectives")
    if objectives is None:
        objectives = state.get("goals")
    if not isinstance(objectives, list) or len(objectives) == 0:
        issues.append("empty_goals")
        reasons.append("账本中 objectives/goals 为空，尚未设定本周量化目标")

    state_week_id = str(state.get("week_id") or "").strip()
    start_str = str(state.get("start_date") or "").strip()
    end_str = str(state.get("end_date") or "").strip()
    stale_reasons: list[str] = []

    if expected_week:
        exp_clean = expected_week.strip()
        sy, sw = parse_week_id(state_week_id)
        ey, ew = parse_week_id(exp_clean)
        if not state_week_id:
            stale_reasons.append(f"账本缺少 week_id（期望当前周 {exp_clean}）")
        elif sy is not None and ey is not None and sw is not None and ew is not None:
            if (sy, sw) < (ey, ew):
                stale_reasons.append(f"账本 week_id={state_week_id} 早于目标周 {exp_clean}")
        elif sw is not None and ew is not None:
            if sw < ew:
                stale_reasons.append(f"账本 week_id={state_week_id} 早于目标周 {exp_clean}")
        elif state_week_id.upper() != exp_clean.upper():
            stale_reasons.append(f"账本 week_id={state_week_id} 与目标周 {exp_clean} 不一致")

    end_date_obj: date | None = None
    if end_str:
        try:
            end_date_obj = date.fromisoformat(end_str)
        except ValueError:
            stale_reasons.append(f"账本 end_date={end_str} 格式无效")
    if end_date_obj is not None and as_of_date > end_date_obj:
        stale_reasons.append(
            f"账本周期已于 {end_str} 结束，当前日期 {as_of_date.isoformat()} 已跨入新自然周 {week_info['iso_week']}"
        )

    sy, sw = parse_week_id(state_week_id)
    if sy is not None and sw is not None and (sy, sw) < (week_info["iso_year"], week_info["iso_week_num"]):
        stale_reasons.append(
            f"账本 week_id={state_week_id} 滞后于当前自然周 {week_info['iso_week']}"
        )

    if not end_str and not state_week_id:
        stale_reasons.append(f"账本缺少 week_id 与起止日期（当前自然周 {week_info['iso_week']}）")
    elif not start_str and not end_str and not stale_reasons and expected_week is None:
        # No period bounds at all; only accept if ISO week matches current ISO week.
        if not (sy == week_info["iso_year"] and sw == week_info["iso_week_num"]):
            stale_reasons.append(
                f"账本缺少起止日期且 week_id={state_week_id or '空'} 无法匹配当前自然周 {week_info['iso_week']}"
            )

    if stale_reasons:
        issues.append("stale_week")
        reasons.extend(stale_reasons)

    raw_goal_status = str(state.get("goal_status") or state.get("goals_status") or "").strip().lower()
    goals_confirmed = state.get("goals_confirmed")
    if goals_confirmed is False or raw_goal_status in UNCONFIRMED_GOAL_STATUSES:
        issues.append("unconfirmed_goals")
        if raw_goal_status:
            reasons.append(f"账本目标状态为 {raw_goal_status}，尚未经主人确认生效")
        else:
            reasons.append("账本标记 goals_confirmed=false，目标尚未经主人确认生效")

    if not issues:
        return True, "active", [], []

    # Priority order for primary_goal_status
    for candidate in ("empty_goals", "stale_week", "unconfirmed_goals"):
        if candidate in issues:
            return False, candidate, issues, reasons
    return False, issues[0], issues, reasons


def build_missing_state_result(
    state_path: Path,
    as_of_override: str | None = None,
    expected_week: str | None = None,
) -> dict[str, Any]:
    """Return a structured non-crashing result when ops/ceo/weekly-state.json is absent."""
    tz = parse_tz_offset("+08:00")
    as_of_dt = parse_iso_datetime(as_of_override, tz) if as_of_override else datetime.now(tz)
    week_info = current_calendar_week_info(as_of_dt)
    target_week = expected_week.strip() if expected_week else week_info["iso_week"]
    reasons = [f"未找到周目标账本文件 {state_path}（当前自然周 {target_week}）"]
    hint = build_goal_inquiry_hint("missing_state_file", week_info, reasons)
    summary = {
        "as_of": as_of_dt.isoformat(timespec="seconds"),
        "project": "",
        "week_id": "",
        "period": "",
        "current_iso_week": week_info["iso_week"],
        "current_week_period": week_info["period"],
        "expected_week": target_week,
        "phase": "",
        "goals_ready": False,
        "goal_status": "missing_state_file",
        "goal_issues": ["missing_state_file"],
        "goal_issue_reasons": reasons,
        "needs_goal_inquiry": True,
        "recommended_action": "ask_and_propose_weekly_goals",
        "goal_inquiry_prompt_hint": hint,
        "current_cadence_tier": "",
        "recommended_cadence_tier": "pending_goals",
        "recommended_cadence": "pending_goals",
        "cadence_change_needed": False,
        "tier_reasons": [
            "本周尚未设定目标（缺少 ops/ceo/weekly-state.json），禁止静默按 0% 空转；请先主动询问主人并附建议草案"
        ],
        "weighted_completion_rate": None,
        "elapsed_week_ratio": week_info["elapsed_week_ratio"],
        "schedule_delta": None,
        "ops_health": {},
        "stagnation_breakers_tripped": [],
        "warnings": [],
    }
    return {
        "schema_version": "1.0",
        "state_path": str(state_path),
        "updated_at": as_of_dt.isoformat(timespec="seconds"),
        "objectives": [],
        "summary": summary,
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
    expected_week: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Evaluate weekly-state.json and return (computed_result, warnings)."""
    if not isinstance(state, dict):
        raise ValueError("weekly-state.json root must be a JSON object.")

    warnings: list[str] = []
    tz = parse_tz_offset(str(state.get("timezone", "+08:00")))
    if as_of_override:
        as_of_dt = parse_iso_datetime(as_of_override, tz)
    else:
        as_of_dt = datetime.now(tz)

    week_info = current_calendar_week_info(as_of_dt)
    target_week = expected_week.strip() if expected_week else week_info["iso_week"]
    goals_ready, goal_status, goal_issues, goal_reasons = detect_goal_readiness(
        state, as_of_dt, expected_week=expected_week
    )
    needs_goal_inquiry = not goals_ready
    recommended_action = (
        "ask_and_propose_weekly_goals" if needs_goal_inquiry else "track_progress"
    )
    goal_inquiry_hint = (
        build_goal_inquiry_hint(goal_status, week_info, goal_reasons)
        if needs_goal_inquiry
        else None
    )

    objectives = state.get("objectives")
    if objectives is None:
        objectives = state.get("goals")
    objectives = objectives if isinstance(objectives, list) else []

    if not objectives:
        start_str = str(state.get("start_date") or "").strip()
        end_str = str(state.get("end_date") or "").strip()
        if start_str and end_str and "stale_week" not in goal_issues:
            elapsed_week_ratio = compute_elapsed_week_ratio(start_str, end_str, as_of_dt, tz)
            period_str = f"{start_str} ~ {end_str}"
        else:
            elapsed_week_ratio = week_info["elapsed_week_ratio"]
            period_str = f"{start_str} ~ {end_str}" if (start_str or end_str) else ""

        summary = {
            "as_of": as_of_dt.isoformat(timespec="seconds"),
            "project": state.get("project", ""),
            "week_id": state.get("week_id", ""),
            "period": period_str,
            "current_iso_week": week_info["iso_week"],
            "current_week_period": week_info["period"],
            "expected_week": target_week,
            "phase": state.get("phase", ""),
            "goals_ready": False,
            "goal_status": goal_status,
            "goal_issues": goal_issues,
            "goal_issue_reasons": goal_reasons,
            "needs_goal_inquiry": True,
            "recommended_action": recommended_action,
            "goal_inquiry_prompt_hint": goal_inquiry_hint,
            "current_cadence_tier": state.get("cadence_tier", ""),
            "recommended_cadence_tier": "pending_goals",
            "recommended_cadence": "pending_goals",
            "cadence_change_needed": False,
            "tier_reasons": [
                "本周尚未设定目标（objectives/goals 为空），禁止静默按 0% 空转；请先主动询问主人并附建议草案"
            ],
            "weighted_completion_rate": None,
            "elapsed_week_ratio": elapsed_week_ratio,
            "schedule_delta": None,
            "ops_health": state.get("ops_health") or {},
            "stagnation_breakers_tripped": [],
            "warnings": warnings,
        }
        result = dict(state)
        result["updated_at"] = as_of_dt.isoformat(timespec="seconds")
        result["objectives"] = []
        result["summary"] = summary
        return result, warnings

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
    start_str = str(state.get("start_date") or "").strip()
    end_str = str(state.get("end_date") or "").strip()
    if start_str and end_str:
        elapsed_week_ratio = compute_elapsed_week_ratio(start_str, end_str, as_of_dt, tz)
        period_str = f"{start_str} ~ {end_str}"
    else:
        elapsed_week_ratio = week_info["elapsed_week_ratio"]
        period_str = ""
    schedule_delta = round(weighted_completion_rate - elapsed_week_ratio, 2)
    rec_tier, tier_reasons = recommend_cadence_tier(
        state,
        weighted_completion_rate,
        schedule_delta,
        finalize_week=finalize_week,
        stagnation_tripped_count=len(stagnation_tripped),
    )
    if needs_goal_inquiry:
        tier_reasons = [
            f"⚠️ 本周尚未设定/确认有效目标（goal_status={goal_status}），须先主动询问主人并附量化目标建议草案确认后再按新周期调频"
        ] + list(tier_reasons)

    summary = {
        "as_of": as_of_dt.isoformat(timespec="seconds"),
        "project": state.get("project", ""),
        "week_id": state.get("week_id", ""),
        "period": period_str,
        "current_iso_week": week_info["iso_week"],
        "current_week_period": week_info["period"],
        "expected_week": target_week,
        "phase": state.get("phase", ""),
        "goals_ready": goals_ready,
        "goal_status": goal_status,
        "goal_issues": goal_issues,
        "goal_issue_reasons": goal_reasons,
        "needs_goal_inquiry": needs_goal_inquiry,
        "recommended_action": recommended_action,
        "goal_inquiry_prompt_hint": goal_inquiry_hint,
        "current_cadence_tier": state.get("cadence_tier", ""),
        "recommended_cadence_tier": rec_tier,
        "recommended_cadence": rec_tier,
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
    cur_label = CADENCE_LABELS.get(cur_tier, cur_tier or "未设定")
    rec_label = CADENCE_LABELS.get(rec_tier, rec_tier or "未设定")
    guard_status = ops.get("external_guard_status", ops.get("ecs_watchdog_status", "N/A"))

    lines: list[str] = []
    proactive_enabled = s.get("proactive_enabled", DEFAULT_PROACTIVE_ENABLED)
    proactive_source = s.get("proactive_source", "default")
    if not proactive_enabled:
        lines.append(
            "### ⏸️ 后台自主推进已关闭（`proactive_enabled=false`）— 纯按需核算模式，禁止自动唤醒与主动催问"
        )
        lines.append("")
        lines.append(
            f"- **自主推进状态**：⏸️ 已关闭（`proactive_source={proactive_source}`）"
            f" ｜ **允许自动唤醒（`should_proactively_wake`）**：`false`"
            f" ｜ **允许主动催问周目标（`should_proactively_ask_goals`）**：`false`"
        )
        lines.append(
            f"- **推荐档位**：**`{rec_label}`** ｜ **推荐动作**：`{s.get('recommended_action')}`"
        )
        if s.get("needs_goal_inquiry"):
            status_label = GOAL_STATUS_LABELS.get(s.get("goal_status", ""), s.get("goal_status", ""))
            lines.append(
                f"- **周目标状态（仅供查看，不主动催问）**：`{s.get('goal_status')}`（{status_label}）"
            )
            if not result.get("objectives"):
                lines.append(
                    f"- **核算时间**：`{s['as_of']}` ｜ **当前自然周时间进度**：`{s['elapsed_week_ratio']:.2f}%`"
                )
                if s.get("warnings"):
                    lines.append("")
                    lines.append("#### 校验提示")
                    for w in s["warnings"]:
                        lines.append(f"- ⚠️ {w}")
                return "\n".join(lines)
        lines.append("")
        lines.append(
            f"#### 附：本周指标如实核算（仅供查看 · {s['week_id'] or '未命名周次'} · {s['period'] or '无周期'}）"
        )
        lines.append("")
    elif s.get("needs_goal_inquiry"):
        status_label = GOAL_STATUS_LABELS.get(s.get("goal_status", ""), s.get("goal_status", ""))
        lines.append(
            f"### ⚠️ {s.get('current_iso_week', '')}（{s.get('current_week_period', '')}）本周尚未设定有效目标 — 需主动询问并给出建议"
        )
        lines.append("")
        lines.append(f"- **检测状态（`goal_status`）**：`{s.get('goal_status')}`（{status_label}）")
        lines.append(f"- **推荐动作（`recommended_action`）**：`{s.get('recommended_action')}`")
        lines.append(
            f"- **主动推进开关**：✅ 已开启（`proactive_source={proactive_source}`"
            f" · `should_proactively_ask_goals={str(bool(s.get('should_proactively_ask_goals'))).lower()}`）"
        )
        if s.get("goal_issue_reasons"):
            lines.append(f"- **检出原因**：{'；'.join(s['goal_issue_reasons'])}")
        if s.get("goal_inquiry_prompt_hint"):
            lines.append(f"- **治理动作要求**：{s['goal_inquiry_prompt_hint']}")
        if not result.get("objectives"):
            lines.append(f"- **核算时间**：`{s['as_of']}` ｜ **当前自然周时间进度**：`{s['elapsed_week_ratio']:.2f}%`")
            if s.get("warnings"):
                lines.append("")
                lines.append("#### 校验提示")
                for w in s["warnings"]:
                    lines.append(f"- ⚠️ {w}")
            return "\n".join(lines)
        lines.append("")
        lines.append(f"#### 附：账本既有记录核算参考（{s['week_id'] or '未命名周次'} · {s['period'] or '无周期'}）")
        lines.append("")
    else:
        lines.append(f"### {s['week_id']}（{s['period']}）目标进度与完成率实时核算")
        lines.append("")

    lines.append(f"- **核算时间**：`{s['as_of']}`")
    if proactive_enabled:
        lines.append(f"- **主动推进开关**：✅ 已开启（`proactive_source={proactive_source}`）")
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
        "--project-root",
        default=None,
        help="Explicit project root path for per-project proactive control lookup (auto-derived if --state matches <root>/ops/ceo/weekly-state.json).",
    )
    parser.add_argument(
        "--proactive-config",
        default=None,
        help="Path to per-project proactive controls JSON (default: $MAIN_CONTROL_PROACTIVE_CONFIG or ~/.t3/project-proactive-controls.json).",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Override evaluation ISO timestamp (e.g. 2026-12-14T13:15:00+08:00).",
    )
    parser.add_argument(
        "--expected-week",
        default=None,
        help="Expected week identifier (e.g. 2026-W52 or W52); flags stale_week if ledger is behind.",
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
        help="Fail with non-zero exit code if weights of non-empty objectives do not sum to 1.0.",
    )
    args = parser.parse_args()

    state_path = Path(args.state)
    project_root = derive_project_root(state_path, args.project_root)
    proactive_config_path = resolve_proactive_config_path(args.proactive_config)
    proactive_control = load_proactive_control(project_root, proactive_config_path)

    state_exists = state_path.exists()
    if not state_exists:
        result = build_missing_state_result(
            state_path,
            as_of_override=args.as_of,
            expected_week=args.expected_week,
        )
        apply_proactive_control(result, proactive_control)
        if args.write_back:
            result["summary"]["warnings"].append(
                "Skipped --write-back because state file does not exist; confirm weekly goals before creating ops/ceo/weekly-state.json."
            )
    else:
        try:
            raw_state = json.loads(state_path.read_text(encoding="utf-8"))
            result, _warnings = evaluate_state(
                raw_state,
                as_of_override=args.as_of,
                allow_overachievement=args.allow_overachievement,
                finalize_week=args.finalize_week,
                strict=args.strict,
                expected_week=args.expected_week,
            )
        except Exception as exc:
            print(f"ERROR: Failed to evaluate {state_path}: {exc}", file=sys.stderr)
            return 1

        apply_proactive_control(result, proactive_control)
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
