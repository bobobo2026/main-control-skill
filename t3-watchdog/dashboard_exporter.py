#!/usr/bin/env python3
"""
dashboard_exporter.py — 零 HTTP 服务、实时静态看板快照导出器

工作原理：
1. 由 `t3_watchdog.py` 在 `kqueue` 捕获 `statev2.sqlite-wal` 变更时（1.5s 节流）自动触发，
   也可通过 `python3 t3_watchdog.py --export-dashboard` 手动立即导出。
2. 全程 `mode=ro` 只读查询 `statev2.sqlite` + `~/.t3-watchdog/state.json` + 当日台账，单次耗时 < 10ms，
   绝不导出任何密钥或 Webhook URL Token。
3. 原子写出两份文件到 `~/.t3-watchdog/`：
   - `live-snapshot.js`：`window.__T3_LIVE_SNAPSHOT__ = {...}`，供浏览器在 `file://` 协议下
     通过动态 `<script src="./live-snapshot.js?t=...">` 每 2 秒无 CORS 零服务热刷新！
   - `dashboard.html`：内联最新初始快照、完整 CSS 变量主题与 SVG 图表的自包含单文件看板
     （同时 100% 兼容 T3 Code 内置 `html_preview` / `html_render` 规范与独立浏览器 `file://` 打开）。
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from t3_watchdog import (
    TASK_ID_RE,
    TICKET_ID_RE,
    canonical_project_root,
    ceo_title_rank,
    classify_error_item,
    clean_digest,
    format_duration,
    is_ceo_title,
    parse_iso_ts,
)


def _extract_label(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    parts = []
    m1 = TASK_ID_RE.search(text)
    if m1:
        parts.append(m1.group(1))
    m2 = TICKET_ID_RE.search(text)
    if m2:
        parts.append(m2.group(1))
    return " / ".join(parts) if parts else None


def _origin_badge(umid: str) -> str:
    if umid.startswith("message:mcp:"):
        return "MCP派发"
    if umid.startswith("scheduled-task-message:"):
        return "定时调度"
    if umid.startswith("message:thread:"):
        return "后台续接"
    return "手动交互"


def build_live_snapshot(
    db_path: Path,
    runtime_dir: Path,
    environment_id: str,
    watchdog_state: Dict[str, Any],
    watchdog_config: Dict[str, Any],
    hub_thread_id: Optional[str],
    webhook_configured: bool,
    daemon_pid: Optional[int] = None,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    now = now_ts if now_ts is not None else time.time()
    now_iso = dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")

    def make_url(tid: str) -> str:
        return f"t3-thread://v2/{environment_id}/{tid}"

    projects_map: Dict[str, Dict[str, Any]] = {}
    running_runs: List[Dict[str, Any]] = []
    recent_completed: List[Dict[str, Any]] = []
    recent_failures: List[Dict[str, Any]] = []
    scheduled_list: List[Dict[str, Any]] = []
    daily_trend: List[Dict[str, Any]] = []
    hourly_pulse: List[Dict[str, Any]] = []
    error_taxonomy: Dict[str, int] = {
        "瞬态超时 / 15m断流": 0,
        "会话握手 / 启动失败": 0,
        "运行期 Provider 中断": 0,
        "不可重试 (地区/参数/模型)": 0,
        "手动或重启打断": 0,
    }
    max_seq = int(watchdog_state.get("last_sequence") or 0)

    if db_path.is_file():
        uri = f"file:{db_path}?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {
                r["name"]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }

            if "orchestration_events" in tables:
                r_seq = conn.execute("SELECT COALESCE(MAX(sequence), 0) AS s FROM orchestration_events").fetchone()
                if r_seq:
                    max_seq = max(max_seq, int(r_seq["s"]))

            # 1. 项目全景基础表
            if "projection_projects" in tables:
                for p in conn.execute(
                    "SELECT project_id, title, workspace_root FROM projection_projects WHERE deleted_at IS NULL"
                ).fetchall():
                    pid = str(p["project_id"])
                    projects_map[pid] = {
                        "project_id": pid,
                        "title": str(p["title"] or "未命名项目"),
                        "workspace_root": str(p["workspace_root"] or ""),
                        "ceo_thread_id": None,
                        "ceo_title": None,
                        "ceo_url": None,
                        "ceo_upgraded_crown": False,
                        "ceo_status": "idle",
                        "thread_count": 0,
                        "running_count": 0,
                        "completed_runs_24h": 0,
                        "failed_runs_24h": 0,
                        "staged_items_count": 0,
                        "scheduled_count": 0,
                        "last_active_ts": 0.0,
                        "last_active_str": "—",
                        "latest_thread_title": None,
                        "latest_summary": None,
                    }

            # 1.5 读取 ~/.t3/project-main-controls.json 绑定主控映射（优先级高于标题回退）
            reg_bound_by_root: Dict[str, str] = {}
            reg_path_cfg = watchdog_config.get("t3_registry_path") or "~/.t3/project-main-controls.json"
            reg_path = Path(os.path.expanduser(str(reg_path_cfg)))
            if reg_path.is_file():
                try:
                    reg_doc = json.loads(reg_path.read_text(encoding="utf-8"))
                    for entry in reg_doc.get("projects", []):
                        if not entry.get("enabled", True):
                            continue
                        raw_r = str(entry.get("root") or "")
                        eroot = canonical_project_root(raw_r) or os.path.abspath(os.path.expanduser(raw_r))
                        mtid = str(entry.get("main_thread_id") or "").strip()
                        if eroot and mtid:
                            reg_bound_by_root[eroot] = mtid
                except Exception:
                    pass
            reg_bound_tids = set(reg_bound_by_root.values())

            # 2. 线程归属与主控识别
            threads_meta: Dict[str, Dict[str, Any]] = {}
            if "orchestration_v2_projection_threads" in tables:
                t_cols = {
                    r["name"]
                    for r in conn.execute("PRAGMA table_info(orchestration_v2_projection_threads)").fetchall()
                }
                sel_prov = "default_provider" if "default_provider" in t_cols else "'antigravity' AS default_provider"
                for t in conn.execute(
                    f"""
                    SELECT thread_id, project_id, title, updated_at, {sel_prov}
                    FROM orchestration_v2_projection_threads
                    WHERE deleted_at IS NULL AND archived_at IS NULL
                    ORDER BY updated_at DESC
                    """
                ).fetchall():
                    tid = str(t["thread_id"])
                    pid = str(t["project_id"])
                    ttitle = str(t["title"] or tid)
                    uts = parse_iso_ts(t["updated_at"]) or 0.0
                    proj = projects_map.get(pid)
                    bound_tid = None
                    if proj and proj.get("workspace_root"):
                        p_root = canonical_project_root(proj["workspace_root"]) or os.path.abspath(
                            os.path.expanduser(proj["workspace_root"])
                        )
                        bound_tid = reg_bound_by_root.get(p_root)
                    title_rank = ceo_title_rank(ttitle)
                    is_bound_ceo = (bound_tid is not None and tid == bound_tid) or (tid in reg_bound_tids)
                    is_ceo = (title_rank > 0) or is_bound_ceo
                    threads_meta[tid] = {
                        "thread_id": tid,
                        "project_id": pid,
                        "title": ttitle,
                        "updated_ts": uts,
                        "is_ceo": is_ceo,
                    }
                    if proj:
                        proj["thread_count"] += 1
                        if uts > proj["last_active_ts"]:
                            proj["last_active_ts"] = uts
                            proj["latest_thread_title"] = ttitle
                        if is_ceo:
                            # 优先级：注册表显式绑定 > 新版 🧭 <项目名>｜大衍4.x (rank 6) > 🧠 <项目名>｜大衍3 (rank 5) > 历史 ⭐ 大衍 (rank 3) > 旧版主控 (rank 1-2)
                            cand_rank = 100 if (bound_tid is not None and tid == bound_tid) else max(1, title_rank)
                            cur_rank = int(proj.get("_ceo_rank") or 0)
                            if proj["ceo_thread_id"] is None or cand_rank > cur_rank:
                                proj["ceo_thread_id"] = tid
                                proj["ceo_title"] = ttitle
                                proj["ceo_url"] = make_url(tid)
                                proj["ceo_upgraded_crown"] = (title_rank >= 2) or (cand_rank >= 100)
                                proj["_ceo_rank"] = cand_rank

            # 3. 7 日趋势 + 24h 小时脉冲 + 在跑容器 + 近期完结 + 异常谱系（单次扫描 projection_runs，仅 ~1500 行极快）
            today_date = dt.datetime.fromtimestamp(now).date()
            day_buckets: Dict[str, Dict[str, int]] = {}
            for offset in range(6, -1, -1):
                d_str = (today_date - dt.timedelta(days=offset)).strftime("%m-%d")
                day_buckets[d_str] = {"completed": 0, "failed": 0}

            now_hour_ts = math.floor(now / 3600.0) * 3600.0
            hourly_buckets: List[Dict[str, Any]] = []
            for h_off in range(23, -1, -1):
                hts = now_hour_ts - h_off * 3600.0
                hourly_buckets.append(
                    {
                        "hour": dt.datetime.fromtimestamp(hts).strftime("%H:00"),
                        "completed": 0,
                        "failed": 0,
                    }
                )

            if "orchestration_v2_projection_runs" in tables:
                all_runs = conn.execute(
                    """
                    SELECT run_id, thread_id, ordinal, provider, status, requested_at, completed_at, payload_json
                    FROM orchestration_v2_projection_runs
                    ORDER BY requested_at DESC
                    """
                ).fetchall()

                for r in all_runs:
                    tid = str(r["thread_id"])
                    tmeta = threads_meta.get(tid)
                    if not tmeta:
                        continue
                    pid = tmeta["project_id"]
                    proj = projects_map.get(pid)
                    ptitle = proj["title"] if proj else "其他项目"
                    status = str(r["status"])
                    req_ts = parse_iso_ts(r["requested_at"])
                    comp_ts = parse_iso_ts(r["completed_at"])
                    pj = json.loads(r["payload_json"]) if r["payload_json"] else {}
                    start_ts = parse_iso_ts(pj.get("startedAt")) or req_ts or now
                    model_sel = pj.get("modelSelection") or {}
                    model_name = str(model_sel.get("model") or r["provider"] or "antigravity")
                    umid = str(pj.get("userMessageId") or "")

                    # 7 日柱状图与 24h 小时脉冲统计
                    if req_ts:
                        d_key = dt.datetime.fromtimestamp(req_ts).strftime("%m-%d")
                        if d_key in day_buckets:
                            if status == "completed":
                                day_buckets[d_key]["completed"] += 1
                            elif status in ("failed", "interrupted"):
                                day_buckets[d_key]["failed"] += 1
                        h_diff = int((now_hour_ts - math.floor(req_ts / 3600.0) * 3600.0) // 3600)
                        if 0 <= h_diff < 24:
                            hb = hourly_buckets[23 - h_diff]
                            if status == "completed":
                                hb["completed"] += 1
                            elif status in ("failed", "interrupted"):
                                hb["failed"] += 1

                    # 24 小时内项目计数
                    if proj and req_ts and (now - req_ts) <= 86400:
                        if status == "completed":
                            proj["completed_runs_24h"] += 1
                        elif status == "failed":
                            proj["failed_runs_24h"] += 1

                    # 正在运行或排队的实时容器
                    if status in ("running", "queued"):
                        if proj:
                            if tmeta["is_ceo"]:
                                proj["ceo_status"] = status
                            else:
                                proj["running_count"] += 1

                        last_act_ts = start_ts
                        last_step_title = "等待响应..."
                        task_label = None
                        if "orchestration_v2_projection_turn_items" in tables:
                            ti = conn.execute(
                                """
                                SELECT type, status, updated_at, json_extract(payload_json, '$.title') AS tt
                                FROM orchestration_v2_projection_turn_items
                                WHERE thread_id = ? AND run_id = ?
                                ORDER BY ordinal DESC LIMIT 1
                                """,
                                (tid, r["run_id"]),
                            ).fetchone()
                            if ti:
                                last_act_ts = parse_iso_ts(ti["updated_at"]) or start_ts
                                step_t = str(ti["tt"] or ti["type"] or "")
                                last_step_title = f"{step_t} ({ti['status']})"
                        if "orchestration_v2_projection_messages" in tables and umid:
                            mr = conn.execute(
                                "SELECT json_extract(payload_json, '$.text') AS txt FROM orchestration_v2_projection_messages WHERE message_id = ?",
                                (umid,),
                            ).fetchone()
                            if mr and mr["txt"]:
                                task_label = _extract_label(mr["txt"])

                        elapsed_sec = max(0.0, now - start_ts)
                        silent_sec = max(0.0, now - last_act_ts)
                        running_runs.append(
                            {
                                "run_id": str(r["run_id"]),
                                "thread_id": tid,
                                "thread_title": tmeta["title"],
                                "project_id": pid,
                                "project_title": ptitle,
                                "url": make_url(tid),
                                "ordinal": int(r["ordinal"]),
                                "status": status,
                                "is_ceo": tmeta["is_ceo"],
                                "model": model_name,
                                "origin": _origin_badge(umid),
                                "task_label": task_label,
                                "started_ts": start_ts,
                                "last_activity_ts": last_act_ts,
                                "elapsed_sec": round(elapsed_sec, 1),
                                "silent_sec": round(silent_sec, 1),
                                "idle_timeout_ratio": min(1.0, round(silent_sec / 900.0, 3)),
                                "last_step": last_step_title[:70],
                            }
                        )

                    # 最近完结的前 12 条（加上为各项目填充最新交付摘要）
                    elif status == "completed" and (
                        len(recent_completed) < 10 or (proj and proj["latest_summary"] is None and not tmeta["is_ceo"])
                    ):
                        digest = None
                        if "orchestration_v2_projection_turn_items" in tables:
                            ar = conn.execute(
                                """
                                SELECT json_extract(payload_json, '$.text') AS txt
                                FROM orchestration_v2_projection_turn_items
                                WHERE thread_id = ? AND run_id = ? AND type = 'assistant_message'
                                ORDER BY ordinal DESC LIMIT 1
                                """,
                                (tid, r["run_id"]),
                            ).fetchone()
                            if ar and ar["txt"]:
                                digest = clean_digest(ar["txt"], max_chars=130)
                        if proj and proj["latest_summary"] is None and digest and not tmeta["is_ceo"]:
                            proj["latest_summary"] = digest
                        if (
                            len(recent_completed) < 10
                            and tid != (hub_thread_id or "")
                            and "全局异常与回执收发秘书" not in tmeta["title"]
                        ):
                            dur = (comp_ts - start_ts) if (comp_ts and start_ts) else None
                            recent_completed.append(
                                {
                                    "thread_id": tid,
                                    "thread_title": tmeta["title"],
                                    "project_title": ptitle,
                                    "url": make_url(tid),
                                    "ordinal": int(r["ordinal"]),
                                    "origin": _origin_badge(umid),
                                    "completed_ts": comp_ts or req_ts or 0,
                                    "completed_str": dt.datetime.fromtimestamp(comp_ts or req_ts or now).strftime("%m-%d %H:%M"),
                                    "duration_str": format_duration(dur),
                                    "digest": digest or "（已完成操作步骤）",
                                }
                            )

                    # 全部历史异常统计 + 最近 18 条明细
                    elif status in ("failed", "interrupted"):
                        err_payload = None
                        if "orchestration_v2_projection_turn_items" in tables:
                            er = conn.execute(
                                """
                                SELECT payload_json FROM orchestration_v2_projection_turn_items
                                WHERE thread_id = ? AND run_id = ? AND type = 'error'
                                ORDER BY ordinal DESC LIMIT 1
                                """,
                                (tid, r["run_id"]),
                            ).fetchone()
                            if er and er["payload_json"]:
                                err_payload = json.loads(er["payload_json"])
                        cls = classify_error_item(status, err_payload)
                        msg_low = cls["message"].lower()
                        title_low = cls["title"].lower()
                        if cls["category"] == "interrupted":
                            error_taxonomy["手动或重启打断"] += 1
                        elif cls["category"] == "fatal":
                            error_taxonomy["不可重试 (地区/参数/模型)"] += 1
                        elif cls["code"] == "STREAM_IDLE_TIMEOUT" or "15 minutes" in msg_low or "timed out" in msg_low:
                            error_taxonomy["瞬态超时 / 15m断流"] += 1
                        elif "session failed to open" in title_low or "could not start" in msg_low:
                            error_taxonomy["会话握手 / 启动失败"] += 1
                        else:
                            error_taxonomy["运行期 Provider 中断"] += 1

                        if len(recent_failures) < 18 and cls["category"] != "ignore":
                            dur = (comp_ts - start_ts) if (comp_ts and start_ts) else None
                            # 检查当前该线程是否已被恢复（存在更新的 completed/running run）
                            latest_r = conn.execute(
                                "SELECT ordinal, status FROM orchestration_v2_projection_runs WHERE thread_id = ? ORDER BY ordinal DESC LIMIT 1",
                                (tid,),
                            ).fetchone()
                            current_thread_status = str(latest_r["status"]) if latest_r else status
                            recovered_after = bool(latest_r and int(latest_r["ordinal"]) > int(r["ordinal"]))
                            recent_failures.append(
                                {
                                    "run_id": str(r["run_id"]),
                                    "thread_id": tid,
                                    "thread_title": tmeta["title"],
                                    "project_title": ptitle,
                                    "url": make_url(tid),
                                    "ordinal": int(r["ordinal"]),
                                    "occurred_ts": comp_ts or req_ts or 0,
                                    "occurred_str": dt.datetime.fromtimestamp(comp_ts or req_ts or now).strftime("%m-%d %H:%M"),
                                    "duration_str": format_duration(dur),
                                    "category": cls["category"],
                                    "code": cls["code"],
                                    "message": cls["message"][:160],
                                    "diagnosis": cls["diagnosis"],
                                    "recovered_after": recovered_after,
                                    "current_thread_status": current_thread_status,
                                }
                            )

            for d_str, counts in day_buckets.items():
                daily_trend.append({"day": d_str, "completed": counts["completed"], "failed": counts["failed"]})
            hourly_pulse = hourly_buckets

            # 4. 定时任务全景
            if "scheduled_tasks" in tables:
                st_cols = {r["name"] for r in conn.execute("PRAGMA table_info(scheduled_tasks)").fetchall()}
                if {"enabled", "schedule_json", "project_id", "last_run_status", "run_count"}.issubset(st_cols):
                    for st in conn.execute(
                        """
                        SELECT task_id, title, enabled, schedule_json, project_id, thread_id,
                               next_run_at, last_run_at, last_run_status, run_count, thread_mode
                        FROM scheduled_tasks
                        ORDER BY enabled DESC, updated_at DESC
                        """
                    ).fetchall():
                        spid = str(st["project_id"] or "")
                        sproj = projects_map.get(spid)
                        if sproj and int(st["enabled"] or 0) == 1:
                            sproj["scheduled_count"] += 1
                        sched_obj = json.loads(st["schedule_json"]) if st["schedule_json"] else {}
                        stype = str(sched_obj.get("type") or "unknown")
                        if stype == "fixed_time":
                            wds = sched_obj.get("weekdays")
                            sched_desc = f"每日 {sched_obj.get('timeOfDay')}" if not wds else f"周{wds} {sched_obj.get('timeOfDay')}"
                        elif stype == "interval":
                            mins = int(sched_obj.get("everyMs", 0)) // 60000
                            sched_desc = f"每 {mins} 分钟"
                        elif stype == "webhook":
                            sched_desc = "事件驱动 Webhook (0轮询)"
                        else:
                            sched_desc = stype
                        stid = str(st["thread_id"]) if st["thread_id"] else None
                        last_ts = parse_iso_ts(st["last_run_at"])
                        scheduled_list.append(
                            {
                                "task_id": str(st["task_id"]),
                                "title": str(st["title"]),
                                "project_title": sproj["title"] if sproj else "全局",
                                "enabled": bool(st["enabled"]),
                                "schedule_type": stype,
                                "schedule_desc": sched_desc,
                                "thread_mode": str(st["thread_mode"] or ""),
                                "thread_url": make_url(stid) if stid else None,
                                "last_run_status": str(st["last_run_status"] or "never"),
                                "last_run_str": dt.datetime.fromtimestamp(last_ts).strftime("%m-%d %H:%M") if last_ts else "尚未触发",
                                "run_count": int(st["run_count"] or 0),
                            }
                        )

    # 5. 融合中间服务区实时桶、待续跑队列与今日静默台账
    quiet_sec = float(watchdog_config.get("all_settled_quiet_seconds", 90))
    staging_buckets: List[Dict[str, Any]] = []
    for pid, b in (watchdog_state.get("project_buckets") or {}).items():
        if pid in projects_map:
            projects_map[pid]["staged_items_count"] = len(b.get("items") or [])
        wait_target = min(15.0, quiet_sec) if b.get("urgent") else quiet_sec
        elapsed_wait = max(0.0, now - float(b.get("last_at") or now))
        rem_sec = max(0.0, float(b.get("next_check_at") or (float(b.get("last_at") or now) + wait_target)) - now)
        staging_buckets.append(
            {
                "project_id": pid,
                "project_title": b.get("project_title") or pid,
                "ceo_title": b.get("ceo_title") or "大衍",
                "ceo_url": make_url(b["ceo_thread_id"]) if b.get("ceo_thread_id") else None,
                "urgent": bool(b.get("urgent")),
                "completed_count": len(b.get("items") or []),
                "failure_count": len(b.get("failures") or []),
                "remaining_sec": round(rem_sec, 1),
                "progress_ratio": min(1.0, round(elapsed_wait / max(1.0, wait_target), 3)),
                "items": [
                    {
                        "thread_title": it.get("thread_title"),
                        "task_label": it.get("task_label"),
                        "duration": it.get("duration"),
                        "digest": it.get("digest"),
                        "heal_note": it.get("heal_note"),
                    }
                    for it in (b.get("items") or [])
                ],
            }
        )

    pending_retries: List[Dict[str, Any]] = []
    for tid, pr in (watchdog_state.get("pending_retries") or {}).items():
        rem = max(0.0, float(pr.get("due_at") or now) - now)
        pending_retries.append(
            {
                "thread_id": tid,
                "thread_title": pr.get("thread_title"),
                "project_title": pr.get("project_title"),
                "url": make_url(tid),
                "code": pr.get("code"),
                "remaining_sec": round(rem, 1),
                "message": str(pr.get("message") or "")[:120],
            }
        )

    # 读取最近 15 条本地台账
    recent_ledger: List[Dict[str, Any]] = []
    ledger_dir = runtime_dir / "ledger"
    if ledger_dir.is_dir():
        files = sorted(ledger_dir.glob("*.ndjson"), reverse=True)[:2]
        raw_lines: List[str] = []
        for lf in files:
            try:
                raw_lines.extend(reversed(lf.read_text(encoding="utf-8").splitlines()))
                if len(raw_lines) >= 15:
                    break
            except Exception:
                pass
        for ln in raw_lines[:15]:
            try:
                recent_ledger.append(json.loads(ln))
            except Exception:
                pass

    # 格式化项目列表并按（有在跑 > 有待汇流 > 最近活跃时间）排序
    projects_list = []
    for proj in projects_map.values():
        proj.pop("_ceo_rank", None)
        ts = proj["last_active_ts"]
        proj["last_active_str"] = dt.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M") if ts > 0 else "—"
        projects_list.append(proj)

    projects_list.sort(
        key=lambda p: (
            1 if p["running_count"] > 0 or p["ceo_status"] == "running" else 0,
            1 if p["staged_items_count"] > 0 else 0,
            1 if p["failed_runs_24h"] > 0 else 0,
            p["last_active_ts"],
        ),
        reverse=True,
    )
    running_runs.sort(key=lambda r: r["elapsed_sec"], reverse=True)

    enabled_sched = [s for s in scheduled_list if s["enabled"]]
    failed_sched = [s for s in enabled_sched if s["last_run_status"] == "failed"]
    ceo_projects = [p for p in projects_list if p["ceo_thread_id"]]
    crown_projects = [p for p in ceo_projects if p["ceo_upgraded_crown"]]

    outage_until = float(watchdog_state.get("global_outage_until") or 0.0)
    global_outage_active = now < outage_until

    return {
        "generated_at_ts": now,
        "generated_at_iso": now_iso,
        "environment_id": environment_id,
        "watchdog": {
            "daemon_pid": daemon_pid,
            "last_sequence": max_seq,
            "hub_thread_id": hub_thread_id,
            "hub_thread_url": make_url(hub_thread_id) if hub_thread_id else None,
            "webhook_configured": webhook_configured,
            "auto_retry_enabled": bool(watchdog_config.get("auto_retry_enabled", True)),
            "completion_staging_enabled": bool(watchdog_config.get("completion_staging_enabled", True)),
            "all_settled_quiet_seconds": int(quiet_sec),
            "retry_cooldown_seconds": int(watchdog_config.get("retry_cooldown_seconds", 20)),
            "global_outage_active": global_outage_active,
            "global_outage_remaining_sec": round(max(0.0, outage_until - now), 0),
            "stats": watchdog_state.get("stats") or {},
        },
        "kpis": {
            "running_containers": len(running_runs),
            "max_silent_sec": round(max((r["silent_sec"] for r in running_runs), default=0.0), 0),
            "staging_buckets_count": len(staging_buckets),
            "pending_retries_count": len(pending_retries),
            "total_projects": len(projects_list),
            "ceo_bound_projects": len(ceo_projects),
            "crown_upgraded_projects": len(crown_projects),
            "scheduled_enabled": len(enabled_sched),
            "scheduled_failed": len(failed_sched),
        },
        "daily_trend": daily_trend,
        "hourly_pulse": hourly_pulse,
        "error_taxonomy": [{"label": k, "count": v} for k, v in error_taxonomy.items()],
        "running_runs": running_runs,
        "staging_buckets": staging_buckets,
        "pending_retries": pending_retries,
        "recent_completed": recent_completed,
        "recent_failures": recent_failures,
        "projects": projects_list,
        "scheduled_tasks": scheduled_list,
        "recent_ledger": recent_ledger,
    }


def export_dashboard_files(
    template_path: Path,
    runtime_dir: Path,
    snapshot: Dict[str, Any],
) -> Tuple[Path, Path]:
    """原子写出 live-snapshot.js 与自包含 dashboard.html。"""
    runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    snap_json = json.dumps(snapshot, ensure_ascii=False)
    # 防止内联 <script> 中出现 </script> 闭合注入
    safe_inline_json = snap_json.replace("</", "<\\/")

    js_path = runtime_dir / "live-snapshot.js"
    js_tmp = runtime_dir / f".live-snapshot.js.tmp.{os.getpid()}"
    js_content = (
        f"window.__T3_LIVE_SNAPSHOT__ = {snap_json};\n"
        f"if (typeof window.__onT3Snapshot === 'function') {{ window.__onT3Snapshot(window.__T3_LIVE_SNAPSHOT__); }}\n"
    )
    js_tmp.write_text(js_content, encoding="utf-8")
    js_tmp.replace(js_path)

    html_path = runtime_dir / "dashboard.html"
    if template_path.is_file():
        tpl = template_path.read_text(encoding="utf-8")
        rendered = tpl.replace("__INLINE_SNAPSHOT_JSON__", safe_inline_json)
        html_tmp = runtime_dir / f".dashboard.html.tmp.{os.getpid()}"
        html_tmp.write_text(rendered, encoding="utf-8")
        html_tmp.replace(html_path)

    return html_path, js_path
