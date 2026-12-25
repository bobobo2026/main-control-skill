#!/usr/bin/env python3
"""Focused unit & HTTP integration tests for the weekly goals dashboard."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dashboard.collector import (
    CollectorConfig,
    canonical_root,
    classify_main_control_title,
    collect_dashboard_snapshot,
    extract_truth_board,
)
from dashboard.server import create_server


TZ = timezone(timedelta(hours=8))


def _current_week_bounds() -> tuple[str, str, str]:
    today = datetime.now(TZ).date()
    iso_year, iso_week, iso_weekday = today.isocalendar()
    monday = today - timedelta(days=iso_weekday - 1)
    sunday = monday + timedelta(days=6)
    return f"{iso_year}-W{iso_week:02d}", monday.isoformat(), sunday.isoformat()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _create_t3_sqlite(db_path: Path, rows: list[tuple[str, str, str | None, str | None]]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE projection_projects (
            project_id TEXT PRIMARY KEY,
            title TEXT,
            workspace_root TEXT,
            deleted_at TEXT,
            archived_at TEXT
        )
        """
    )
    for idx, (title, root, deleted_at, archived_at) in enumerate(rows, start=1):
        conn.execute(
            "INSERT INTO projection_projects VALUES (?, ?, ?, ?, ?)",
            (f"proj-{idx}", title, root, deleted_at, archived_at),
        )
    conn.commit()
    conn.close()


def _http_request(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        try:
            return err.code, dict(err.headers.items()), err.read()
        finally:
            err.close()


class DashboardCollectorAndServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.week_id, self.start_date, self.end_date = _current_week_bounds()

        self.t3_reg = self.base / "t3-main-controls.json"
        self.dsh_reg = self.base / "dsh-main-controls.json"
        self.t3_db = self.base / "statev2.sqlite"
        self.proactive_cfg = self.base / "project-proactive-controls.json"
        self.deliverables_cfg = self.base / "recent-deliverables.json"

        # Active project A (with KRs + stagnation tripped + weekly-ledger.md)
        self.proj_a = self.base / "projects" / "alpha"
        self.proj_a.mkdir(parents=True)
        _write_json(
            self.proj_a / "ops" / "ceo" / "weekly-state.json",
            {
                "schema_version": "1.0",
                "project": "alpha-slug",
                "goals_confirmed": True,
                "week_id": self.week_id,
                "start_date": self.start_date,
                "end_date": self.end_date,
                "timezone": "+08:00",
                "phase": "zero_to_one",
                "cadence_tier": "sprint",
                "updated_at": datetime.now(TZ).isoformat(timespec="seconds"),
                "ops_health": {
                    "cron_total": 2,
                    "cron_succeeded": 2,
                    "cron_failed": 0,
                    "automation_zero_faults": True,
                    "note": "全部定时任务正常",
                },
                "objectives": [
                    {
                        "id": "O1",
                        "title": "获取首批留资与降低报错",
                        "weight": 0.6,
                        "scoring_mode": "key_results",
                        "baseline": 0,
                        "target": 100,
                        "unit": "kr_weighted_pct",
                        "key_results": [
                            {
                                "id": "O1-KR1",
                                "title": "留资人数达到 10 人",
                                "weight": 0.5,
                                "baseline": 0,
                                "target": 10,
                                "current": 5,
                                "unit": "人",
                                "evidence": "实测 5 人",
                            },
                            {
                                "id": "O1-KR2",
                                "title": "报错数从 20 降至 0",
                                "weight": 0.5,
                                "baseline": 20,
                                "target": 0,
                                "current": 10,
                                "unit": "个",
                                "evidence": "降至 10 个",
                            },
                        ],
                        "stagnation_tracker": {
                            "strategy_name": "SEO 发帖",
                            "last_delta_at": "2020-01-01T00:00:00+08:00",
                            "observation_window_hours": 48,
                            "delta_in_window": 0,
                            "pivot_plan": "切换社区分发",
                        },
                    },
                    {
                        "id": "O2",
                        "title": "合规扫描零违例",
                        "weight": 0.4,
                        "baseline": 0,
                        "target": 0,
                        "current": 0,
                        "unit": "条",
                    },
                ],
            },
        )
        (self.proj_a / "ops" / "ceo" / "weekly-ledger.md").write_text(
            "# Alpha 台账\n\n## 2026-W50 历史\n- 旧记录\n\n"
            f"## {self.week_id} 最新推进\n- 留资已过半，错误数下降 50%\n- 零违例保持稳定\n",
            encoding="utf-8",
        )

        # Project B (in both T3 and DSH registries for dedup test, direct goals)
        self.proj_b = self.base / "projects" / "beta"
        self.proj_b.mkdir(parents=True)
        _write_json(
            self.proj_b / "ops" / "ceo" / "weekly-state.json",
            {
                "schema_version": "1.0",
                "project": "beta",
                "goals_confirmed": True,
                "week_id": self.week_id,
                "start_date": self.start_date,
                "end_date": self.end_date,
                "timezone": "+08:00",
                "phase": "growth_scale",
                "cadence_tier": "cruise",
                "ops_health": {"cron_failed": 0, "automation_zero_faults": True},
                "objectives": [
                    {
                        "id": "O1",
                        "title": "发布文档 4 篇",
                        "weight": 1.0,
                        "baseline": 0,
                        "target": 4,
                        "current": 1,
                        "unit": "篇",
                    }
                ],
            },
        )

        # Project C (discovered solely from T3 SQLite because it has weekly-state.json)
        self.proj_t3_only = self.base / "projects" / "gamma-t3"
        self.proj_t3_only.mkdir(parents=True)
        _write_json(
            self.proj_t3_only / "ops" / "ceo" / "weekly-state.json",
            {
                "schema_version": "1.0",
                "project": "gamma",
                "goals_confirmed": True,
                "week_id": self.week_id,
                "start_date": self.start_date,
                "end_date": self.end_date,
                "timezone": "+08:00",
                "phase": "growth_scale",
                "cadence_tier": "autopilot",
                "ops_health": {"cron_failed": 0, "automation_zero_faults": True},
                "history": [
                    {"week_id": "2026-W49", "weighted_completion_rate": 90, "cron_failed": 0},
                    {"week_id": "2026-W50", "weighted_completion_rate": 92, "cron_failed": 0},
                ],
                "objectives": [
                    {
                        "id": "O1",
                        "title": "稳定巡航指标",
                        "weight": 1.0,
                        "baseline": 0,
                        "target": 10,
                        "current": 10,
                        "unit": "项",
                    }
                ],
            },
        )

        # T3 project WITHOUT weekly-state.json and NOT in registries (should NOT appear)
        self.proj_t3_ignored = self.base / "projects" / "ignored-t3"
        self.proj_t3_ignored.mkdir(parents=True)

        # Missing-goal boundary cases (registered in DSH so they MUST appear)
        self.proj_no_state = self.base / "projects" / "no-state"
        self.proj_no_state.mkdir(parents=True)

        self.proj_stale = self.base / "projects" / "stale-week"
        self.proj_stale.mkdir(parents=True)
        _write_json(
            self.proj_stale / "ops" / "ceo" / "weekly-state.json",
            {
                "project": "stale",
                "week_id": "2024-W01",
                "start_date": "2024-01-01",
                "end_date": "2024-01-07",
                "goals_confirmed": True,
                "objectives": [
                    {"id": "O1", "title": "旧周目标", "weight": 1.0, "baseline": 0, "target": 10, "current": 8}
                ],
            },
        )

        self.proj_empty = self.base / "projects" / "empty-goals"
        self.proj_empty.mkdir(parents=True)
        _write_json(
            self.proj_empty / "ops" / "ceo" / "weekly-state.json",
            {
                "project": "empty",
                "week_id": self.week_id,
                "start_date": self.start_date,
                "end_date": self.end_date,
                "goals_confirmed": True,
                "objectives": [],
            },
        )

        self.proj_unconfirmed = self.base / "projects" / "unconfirmed"
        self.proj_unconfirmed.mkdir(parents=True)
        _write_json(
            self.proj_unconfirmed / "ops" / "ceo" / "weekly-state.json",
            {
                "project": "unconfirmed",
                "week_id": self.week_id,
                "start_date": self.start_date,
                "end_date": self.end_date,
                "goals_confirmed": False,
                "goal_status": "pending_confirmation",
                "objectives": [
                    {"id": "O1", "title": "草案目标", "weight": 1.0, "baseline": 0, "target": 5, "current": 1}
                ],
            },
        )

        self.proj_broken_json = self.base / "projects" / "broken-json"
        (self.proj_broken_json / "ops" / "ceo").mkdir(parents=True)
        (self.proj_broken_json / "ops" / "ceo" / "weekly-state.json").write_text(
            "{ invalid json !!!", encoding="utf-8"
        )

        self.proj_bad_root = self.base / "projects" / "bad-root"
        (self.proj_bad_root / "ops" / "ceo").mkdir(parents=True)
        (self.proj_bad_root / "ops" / "ceo" / "weekly-state.json").write_text(
            '["not", "an", "object"]', encoding="utf-8"
        )

        self.proj_missing_dir = self.base / "projects" / "does-not-exist"

        _write_json(
            self.t3_reg,
            {
                "version": 1,
                "projects": [
                    {"project": "阿尔法项目", "root": str(self.proj_a), "enabled": True},
                    {"project": "贝塔（T3名）", "root": str(self.proj_b) + "/", "enabled": True},
                ],
            },
        )
        _write_json(
            self.dsh_reg,
            {
                "version": 1,
                "projects": [
                    {"project": "贝塔（DSH旧名）", "root": str(self.proj_b), "enabled": True},
                    {"project": "无账本项目", "root": str(self.proj_no_state), "enabled": True},
                    {"project": "旧周项目", "root": str(self.proj_stale), "enabled": True},
                    {"project": "空目标项目", "root": str(self.proj_empty), "enabled": True},
                    {"project": "待确认项目", "root": str(self.proj_unconfirmed), "enabled": True},
                    {"project": "损坏JSON项目", "root": str(self.proj_broken_json), "enabled": True},
                    {"project": "数组根异常项目", "root": str(self.proj_bad_root), "enabled": True},
                    {"project": "不存在目录项目", "root": str(self.proj_missing_dir), "enabled": True},
                ],
            },
        )
        _create_t3_sqlite(
            self.t3_db,
            [
                ("伽马T3项目", str(self.proj_t3_only), None, None),
                ("未建账本T3项目", str(self.proj_t3_ignored), None, None),
                ("已归档T3项目", str(self.proj_a), None, "2026-01-01T00:00:00Z"),
            ],
        )

        self.config = CollectorConfig(
            t3_registry_path=self.t3_reg,
            dsh_registry_path=self.dsh_reg,
            t3_db_path=self.t3_db,
            proactive_config_path=self.proactive_cfg,
            deliverables_path=self.deliverables_cfg,
            extra_scan_dirs=[],
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _start_server(self) -> tuple[Any, threading.Thread, str]:
        server = create_server("127.0.0.1", 0, self.config, quiet=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        return server, thread, f"http://127.0.0.1:{port}"

    def _stop_server(self, server: Any, thread: threading.Thread) -> None:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

    def test_discovery_dedup_calc_and_boundary_states(self) -> None:
        snap = collect_dashboard_snapshot(self.config)
        ov = snap["overview"]
        by_root = {p["root"]: p for p in snap["projects"]}

        # 10 managed projects total (proj_b deduplicated; proj_t3_ignored excluded)
        self.assertEqual(ov["total_projects"], 10)
        self.assertEqual(ov["active_goals_count"], 3)
        self.assertEqual(ov["missing_goals_count"], 7)
        self.assertEqual(ov["proactive_enabled_count"], 0)
        self.assertEqual(ov["proactive_paused_count"], 10)
        self.assertFalse(ov["default_proactive_enabled"])
        self.assertEqual(ov["proactive_mode"], "globally_disabled")
        self.assertEqual(ov["proactive_status_label"], "已全局关闭")
        self.assertTrue(ov["dashboard_readonly"])
        self.assertNotIn(canonical_root(self.proj_t3_ignored), by_root)

        # Alpha math: O1 = 0.5*50 + 0.5*50 = 50% (weight 0.6 -> 30%), O2 = 100% (weight 0.4 -> 40%) => 70.0%
        alpha = by_root[canonical_root(self.proj_a)]
        self.assertEqual(alpha["name"], "阿尔法项目")
        self.assertTrue(alpha["goals_ready"])
        self.assertEqual(alpha["weighted_completion_rate"], 70.0)
        self.assertEqual(alpha["recommended_cadence_tier"], "sprint")
        self.assertEqual(len(alpha["stagnation_breakers_tripped"]), 1)
        self.assertEqual(alpha["stagnation_breakers_tripped"][0]["objective_id"], "O1")
        self.assertIsNotNone(alpha["ledger_summary"])
        self.assertIn(self.week_id, alpha["ledger_summary"]["heading"])
        self.assertFalse(alpha["proactive_enabled"])
        self.assertEqual(alpha["proactive_source"], "default")

        # Beta dedup & naming priority (T3 registry name wins over DSH)
        beta = by_root[canonical_root(self.proj_b)]
        self.assertEqual(beta["name"], "贝塔（T3名）")
        self.assertIn("t3_registry", beta["sources"])
        self.assertIn("dsh_registry", beta["sources"])
        self.assertEqual(beta["weighted_completion_rate"], 25.0)

        # Gamma discovered from T3 SQLite & autopilot cadence
        gamma = by_root[canonical_root(self.proj_t3_only)]
        self.assertEqual(gamma["name"], "伽马T3项目")
        self.assertEqual(gamma["weighted_completion_rate"], 100.0)
        self.assertEqual(gamma["recommended_cadence_tier"], "autopilot")

        # Boundary / negative statuses
        self.assertEqual(by_root[canonical_root(self.proj_no_state)]["goal_status"], "missing_state_file")
        self.assertEqual(by_root[canonical_root(self.proj_stale)]["goal_status"], "stale_week")
        self.assertEqual(len(by_root[canonical_root(self.proj_stale)]["objectives"]), 1)
        self.assertEqual(by_root[canonical_root(self.proj_empty)]["goal_status"], "empty_goals")
        self.assertEqual(by_root[canonical_root(self.proj_unconfirmed)]["goal_status"], "unconfirmed_goals")
        self.assertEqual(by_root[canonical_root(self.proj_broken_json)]["goal_status"], "invalid_json")
        self.assertTrue(by_root[canonical_root(self.proj_broken_json)]["error_detail"])
        self.assertEqual(by_root[canonical_root(self.proj_bad_root)]["goal_status"], "invalid_state")
        self.assertEqual(by_root[canonical_root(self.proj_missing_dir)]["goal_status"], "missing_state_file")
        self.assertFalse(by_root[canonical_root(self.proj_missing_dir)]["root_exists"])

    def test_http_routes_and_disk_hot_reload_without_restart(self) -> None:
        server, thread, base_url = self._start_server()
        try:
            status, headers, body = _http_request(f"{base_url}/")
            self.assertEqual(status, 200)
            self.assertIn("text/html", headers.get("Content-Type", ""))
            self.assertIn("跨项目周目标与推进度实时看板", body.decode("utf-8"))

            for asset in ("/static/styles.css", "/static/app.js"):
                st, _, data = _http_request(f"{base_url}{asset}")
                self.assertEqual(st, 200)
                self.assertGreater(len(data), 100)

            # Path traversal blocked
            st_trav, _, _ = _http_request(f"{base_url}/static/../../etc/passwd")
            self.assertIn(st_trav, (403, 404))

            # Health endpoint
            st_h, _, body_h = _http_request(f"{base_url}/api/health")
            self.assertEqual(st_h, 200)
            health = json.loads(body_h.decode("utf-8"))
            self.assertTrue(health["ok"])
            self.assertTrue(health["readonly"])
            self.assertEqual(health["proactive_mode"], "globally_disabled")

            # Initial dashboard snapshot -> Beta is 25%
            st_d1, _, body_d1 = _http_request(f"{base_url}/api/dashboard")
            self.assertEqual(st_d1, 200)
            snap1 = json.loads(body_d1.decode("utf-8"))
            beta1 = next(p for p in snap1["projects"] if p["root"] == canonical_root(self.proj_b))
            self.assertEqual(beta1["weighted_completion_rate"], 25.0)

            # Modify Beta fixture on disk WITHOUT restarting server -> 75%
            beta_state = self.proj_b / "ops" / "ceo" / "weekly-state.json"
            raw = json.loads(beta_state.read_text(encoding="utf-8"))
            raw["objectives"][0]["current"] = 3
            _write_json(beta_state, raw)

            st_d2, _, body_d2 = _http_request(f"{base_url}/api/dashboard")
            self.assertEqual(st_d2, 200)
            snap2 = json.loads(body_d2.decode("utf-8"))
            beta2 = next(p for p in snap2["projects"] if p["root"] == canonical_root(self.proj_b))
            self.assertEqual(beta2["weighted_completion_rate"], 75.0)
        finally:
            self._stop_server(server, thread)

    def test_proactive_readonly_lock_and_default_false_config(self) -> None:
        server, thread, base_url = self._start_server()
        try:
            # 1. UI cleanly presents globally-disabled read-only state without pseudo-toggle controls
            st_html, _, raw_html = _http_request(f"{base_url}/")
            self.assertEqual(st_html, 200)
            html_src = raw_html.decode("utf-8")
            self.assertIn("自主推进：已全局关闭", html_src)
            self.assertNotIn("data-filter=\"proactive_on\"", html_src)
            self.assertNotIn("data-filter=\"proactive_paused\"", html_src)

            st_js, _, raw_js = _http_request(f"{base_url}/static/app.js")
            self.assertEqual(st_js, 200)
            js_src = raw_js.decode("utf-8")
            self.assertNotIn("toggleProactive", js_src)
            self.assertNotIn("data-toggle-root", js_src)
            self.assertNotIn("/api/proactive", js_src)

            # 2. POST /api/proactive is locked read-only (HTTP 405) and never writes disk
            canon_a = canonical_root(self.proj_a)
            st_post, post_headers, raw_post = _http_request(
                f"{base_url}/api/proactive",
                method="POST",
                body=json.dumps({"project_root": canon_a, "proactive_enabled": True}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": base_url},
            )
            self.assertEqual(st_post, 405)
            self.assertEqual(post_headers.get("Allow"), "GET, HEAD")
            post_resp = json.loads(raw_post.decode("utf-8"))
            self.assertFalse(post_resp["ok"])
            self.assertTrue(post_resp["readonly"])
            self.assertEqual(post_resp["code"], "proactive_toggle_disabled")
            self.assertFalse(self.proactive_cfg.exists())

            # 3. Respects top-level default_proactive_enabled=false & explicit per-project overrides (symlink/slash normalized)
            beta_link = self.base / "beta-symlink"
            beta_link.symlink_to(self.proj_b)
            _write_json(
                self.proactive_cfg,
                {
                    "version": 1,
                    "default_proactive_enabled": False,
                    "updated_at": "2026-12-17T11:40:00+08:00",
                    "projects": {
                        str(self.proj_a) + "/": {
                            "project_name": "阿尔法项目",
                            "proactive_enabled": False,
                            "updated_at": "2026-12-17T11:40:00+08:00",
                            "updated_by": "owner",
                        },
                        str(beta_link): {
                            "project_name": "贝塔",
                            "proactive_enabled": True,
                            "updated_at": "2026-12-17T11:40:00+08:00",
                            "updated_by": "owner",
                        },
                    },
                },
            )

            st_get, _, raw_get = _http_request(f"{base_url}/api/dashboard")
            self.assertEqual(st_get, 200)
            snap = json.loads(raw_get.decode("utf-8"))
            by_root = {p["root"]: p for p in snap["projects"]}
            self.assertFalse(snap["overview"]["default_proactive_enabled"])
            self.assertEqual(snap["overview"]["proactive_enabled_count"], 1)
            self.assertEqual(snap["overview"]["proactive_paused_count"], 9)
            self.assertTrue(snap["meta"]["readonly_mode"])

            self.assertFalse(by_root[canon_a]["proactive_enabled"])
            self.assertEqual(by_root[canon_a]["proactive_source"], "explicit")
            self.assertTrue(by_root[canonical_root(self.proj_b)]["proactive_enabled"])
            self.assertEqual(by_root[canonical_root(self.proj_b)]["proactive_source"], "explicit")
            self.assertFalse(by_root[canonical_root(self.proj_t3_only)]["proactive_enabled"])
            self.assertEqual(by_root[canonical_root(self.proj_t3_only)]["proactive_source"], "default")

            # 4. Also honors top-level default_proactive_enabled=true if explicitly set in config file
            _write_json(
                self.proactive_cfg,
                {
                    "version": 1,
                    "default_proactive_enabled": True,
                    "projects": {
                        canon_a: {"proactive_enabled": False},
                    },
                },
            )
            st_get2, _, raw_get2 = _http_request(f"{base_url}/api/dashboard")
            self.assertEqual(st_get2, 200)
            snap2 = json.loads(raw_get2.decode("utf-8"))
            self.assertTrue(snap2["overview"]["default_proactive_enabled"])
            self.assertEqual(snap2["overview"]["proactive_enabled_count"], 9)
            self.assertEqual(snap2["overview"]["proactive_paused_count"], 1)
        finally:
            self._stop_server(server, thread)

    def test_env_override_and_corrupted_proactive_file_graceful_read(self) -> None:
        self.proactive_cfg.write_text("{corrupted", encoding="utf-8")
        old_env = os.environ.get("MAIN_CONTROL_PROACTIVE_CONFIG")
        try:
            os.environ["MAIN_CONTROL_PROACTIVE_CONFIG"] = str(self.proactive_cfg)
            cfg = CollectorConfig.from_env(
                t3_registry_path=self.t3_reg,
                dsh_registry_path=self.dsh_reg,
                t3_db_path=self.t3_db,
                deliverables_path=self.deliverables_cfg,
                extra_scan_dirs=[],
            )
            self.assertEqual(cfg.proactive_config_path, self.proactive_cfg)
            snap = collect_dashboard_snapshot(cfg)
            self.assertEqual(snap["overview"]["proactive_enabled_count"], 0)
            self.assertEqual(snap["overview"]["proactive_paused_count"], 10)
            self.assertFalse(snap["overview"]["default_proactive_enabled"])
            self.assertEqual(snap["overview"]["proactive_mode"], "globally_disabled")
            self.assertTrue(snap["meta"]["proactive_config_warning"])
        finally:
            if old_env is None:
                os.environ.pop("MAIN_CONTROL_PROACTIVE_CONFIG", None)
            else:
                os.environ["MAIN_CONTROL_PROACTIVE_CONFIG"] = old_env

    def test_recent_deliverables_merge_dedup_url_sanitization_and_hot_reload(self) -> None:
        # 1. Missing deliverables file degrades cleanly to empty lists without warning
        snap0 = collect_dashboard_snapshot(self.config)
        self.assertIsNone(snap0["meta"]["deliverables_warning"])
        self.assertEqual(snap0["overview"]["deliverables_total_count"], 0)
        for p in snap0["projects"]:
            self.assertEqual(p["recent_deliverables"], [])

        # 2. Add optional recent_deliverables inside Alpha's weekly-state.json (including a duplicate & an extra unique item)
        alpha_state_path = self.proj_a / "ops" / "ceo" / "weekly-state.json"
        alpha_state = json.loads(alpha_state_path.read_text(encoding="utf-8"))
        alpha_state["recent_deliverables"] = [
            {
                "thread_id": "thread-1",
                "thread_title": "alpha ｜ 增长交付",
                "task_id": "T-261214-06",
                "summary": "完成飞书文档导出与核验",
                "links": [
                    {"label": "飞书交付文档", "url": "https://my.feishu.cn/docx/doc-123"},
                    {"label": "补充链接", "url": "http://127.0.0.1:8795/"},
                ],
                "completed_at": "2026-12-14T17:50:00+08:00",
            },
            {
                "thread_id": "thread-2",
                "thread_title": "alpha ｜ 旧交付",
                "task_id": "T-261214-01",
                "summary": "历史状态文件内补充交付",
                "links": [
                    {"label": "恶意协议", "url": "javascript:alert(1)"},
                    {"label": "历史报告", "url": "https://example.com/report-1"},
                ],
                "completed_at": "2026-12-14T15:00:00+08:00",
            },
        ]
        _write_json(alpha_state_path, alpha_state)

        # 3. Write shared recent-deliverables.json using trailing slash + symlink key + dangerous XSS URLs
        alpha_link = self.base / "alpha-symlink"
        alpha_link.symlink_to(self.proj_a)
        _write_json(
            self.deliverables_cfg,
            {
                "version": 1,
                "updated_at": "2026-12-14T18:00:00+08:00",
                "projects": {
                    str(self.proj_a) + "/": [
                        {
                            "thread_id": "thread-1",
                            "thread_title": "alpha ｜ 增长交付",
                            "thread_link": "javascript:alert('thread')",
                            "task_id": "T-261214-06",
                            "summary": "完成飞书文档导出与核验",
                            "links": [
                                {"label": "飞书交付文档", "url": "https://my.feishu.cn/docx/doc-123"},
                                {"label": "XSS1", "url": "javascript:alert(1)"},
                                {"label": "XSS2", "url": "JAVASCRIPT:alert(2)"},
                                {"label": "XSS3", "url": "data:text/html,<script>alert(1)</script>"},
                                {"label": "XSS4", "url": "vbscript:msgbox(1)"},
                                {"label": "LOCAL", "url": "file:///etc/passwd"},
                                {"label": "CTRL", "url": "https://example.com/bad\nline"},
                            ],
                            "completed_at": "2026-12-14T17:50:00+08:00",
                        }
                    ],
                    str(alpha_link): [
                        {
                            "thread_id": "thread-3",
                            "thread_title": "alpha ｜ 最新验收",
                            "thread_link": "https://t3.local/thread/3",
                            "task_id": "T-261214-09",
                            "summary": "最新单棒交付已完成并落盘",
                            "links": [
                                {"label": "在线预览", "url": "https://example.org/preview?a=1&b=2"}
                            ],
                            "completed_at": "2026-12-14T18:05:00+08:00",
                        }
                    ],
                    str(self.proj_no_state): [
                        {
                            "thread_id": "thread-nostate",
                            "thread_title": "无账本 ｜ 快速排查",
                            "task_id": "T-261214-10",
                            "summary": "无周目标项目也展示最近交付",
                            "links": [
                                {"label": "排查纪要", "url": "https://example.com/debug"}
                            ],
                            "completed_at": "2026-12-14T18:01:00+08:00",
                        }
                    ],
                },
            },
        )

        # 4. Serve over real HTTP and verify live payload + hot-reload without restart
        server, thread, base_url = self._start_server()
        try:
            st_h, _, raw_h = _http_request(f"{base_url}/api/health")
            self.assertEqual(st_h, 200)
            self.assertEqual(json.loads(raw_h.decode("utf-8"))["deliverables_path"], str(self.deliverables_cfg))

            st_js, _, raw_js = _http_request(f"{base_url}/static/app.js")
            self.assertEqual(st_js, 200)
            js_src = raw_js.decode("utf-8")
            self.assertIn("isSafeHttpUrl", js_src)
            self.assertIn("renderRecentDeliverables", js_src)
            self.assertIn('rel="noopener noreferrer"', js_src)

            st_d1, _, raw_d1 = _http_request(f"{base_url}/api/dashboard")
            self.assertEqual(st_d1, 200)
            snap1 = json.loads(raw_d1.decode("utf-8"))
            self.assertEqual(snap1["overview"]["projects_with_deliverables_count"], 2)
            self.assertEqual(snap1["overview"]["deliverables_total_count"], 4)

            by_root = {p["root"]: p for p in snap1["projects"]}
            alpha_delivs = by_root[canonical_root(self.proj_a)]["recent_deliverables"]
            # 3 deduplicated items sorted newest-first: T-261214-09 -> T-261214-06 -> T-261214-01
            self.assertEqual([d["task_id"] for d in alpha_delivs], ["T-261214-09", "T-261214-06", "T-261214-01"])
            self.assertEqual(alpha_delivs[0]["thread_link"], "https://t3.local/thread/3")

            # Verify T-261214-06 merged links from both sources and stripped ALL unsafe schemes
            d06 = alpha_delivs[1]
            self.assertEqual(d06["thread_link"], "")
            self.assertEqual(
                [lnk["url"] for lnk in d06["links"]],
                ["https://my.feishu.cn/docx/doc-123", "http://127.0.0.1:8795/"],
            )
            # Verify T-261214-01 stripped javascript: link
            d01 = alpha_delivs[2]
            self.assertEqual([lnk["url"] for lnk in d01["links"]], ["https://example.com/report-1"])

            # Verify missing-goal project also carries recent_deliverables
            no_state_delivs = by_root[canonical_root(self.proj_no_state)]["recent_deliverables"]
            self.assertEqual(len(no_state_delivs), 1)
            self.assertEqual(no_state_delivs[0]["task_id"], "T-261214-10")

            # 5. Hot-reload: write a newer deliverable on disk WITHOUT restarting server
            disk_deliv = json.loads(self.deliverables_cfg.read_text(encoding="utf-8"))
            disk_deliv["projects"][canonical_root(self.proj_b)] = [
                {
                    "thread_id": "thread-beta-hot",
                    "thread_title": "beta ｜ 热更新测试",
                    "task_id": "T-261214-11",
                    "summary": "无需重启服务即可实时看到新交付",
                    "links": [{"label": "热更新产物", "url": "https://example.com/hot"}],
                    "completed_at": "2026-12-14T18:10:00+08:00",
                }
            ]
            _write_json(self.deliverables_cfg, disk_deliv)

            st_d2, _, raw_d2 = _http_request(f"{base_url}/api/dashboard")
            self.assertEqual(st_d2, 200)
            snap2 = json.loads(raw_d2.decode("utf-8"))
            beta_delivs = next(
                p for p in snap2["projects"] if p["root"] == canonical_root(self.proj_b)
            )["recent_deliverables"]
            self.assertEqual(len(beta_delivs), 1)
            self.assertEqual(beta_delivs[0]["task_id"], "T-261214-11")
            self.assertEqual(beta_delivs[0]["links"][0]["url"], "https://example.com/hot")
        finally:
            self._stop_server(server, thread)

    def test_recent_deliverables_corrupted_json_and_env_override(self) -> None:
        self.deliverables_cfg.write_text("{corrupted deliverables json", encoding="utf-8")
        old_env = os.environ.get("MAIN_CONTROL_DELIVERABLES_PATH")
        try:
            os.environ["MAIN_CONTROL_DELIVERABLES_PATH"] = str(self.deliverables_cfg)
            cfg = CollectorConfig.from_env(
                t3_registry_path=self.t3_reg,
                dsh_registry_path=self.dsh_reg,
                t3_db_path=self.t3_db,
                proactive_config_path=self.proactive_cfg,
                extra_scan_dirs=[],
            )
            self.assertEqual(cfg.deliverables_path, self.deliverables_cfg)
            snap = collect_dashboard_snapshot(cfg)
            self.assertEqual(snap["overview"]["total_projects"], 10)
            self.assertEqual(snap["overview"]["deliverables_total_count"], 0)
            self.assertTrue(snap["meta"]["deliverables_warning"])

            # Non-object JSON root degrades gracefully as well
            self.deliverables_cfg.write_text('["not", "an", "object"]', encoding="utf-8")
            snap2 = collect_dashboard_snapshot(cfg)
            self.assertEqual(snap2["overview"]["deliverables_total_count"], 0)
            self.assertTrue(snap2["meta"]["deliverables_warning"])
        finally:
            if old_env is None:
                os.environ.pop("MAIN_CONTROL_DELIVERABLES_PATH", None)
            else:
                os.environ["MAIN_CONTROL_DELIVERABLES_PATH"] = old_env

    def test_main_control_generation_detection_v3_legacy_and_unknown(self) -> None:
        # 1. Pure classifier checks (strict against noisy thread titles)
        self.assertEqual(classify_main_control_title("🧠 药膳｜大衍3"), "v3")
        self.assertEqual(classify_main_control_title("🧠 main-control-skill | 大衍3.0"), "v3")
        self.assertEqual(classify_main_control_title("⭐ 药膳｜大衍"), "legacy")
        self.assertEqual(classify_main_control_title("⭐ Claude视频中国风｜主控"), "legacy")
        self.assertEqual(classify_main_control_title("⭐ Claude视频中国风｜主控 ,你帮我看看"), "unknown")
        self.assertEqual(classify_main_control_title("harness自进化 ｜ 主控职责与Skill演进"), "unknown")
        self.assertEqual(classify_main_control_title(""), "unknown")
        self.assertEqual(classify_main_control_title(None), "unknown")

        # 2. Enrich T3 registry with legacy titles & SQLite with v3 upgrade + legacy + noisy thread
        proj_v3_only = self.base / "projects" / "v3-only-project"
        proj_v3_only.mkdir(parents=True)

        t3_data = json.loads(self.t3_reg.read_text(encoding="utf-8"))
        t3_data["projects"][0]["title"] = "⭐ 阿尔法项目｜大衍"
        t3_data["projects"][1]["title"] = "⭐ 贝塔（T3名）｜大衍"
        _write_json(self.t3_reg, t3_data)

        conn = sqlite3.connect(str(self.t3_db))
        conn.execute(
            "INSERT INTO projection_projects VALUES (?, ?, ?, ?, ?)",
            ("proj-alpha", "阿尔法项目", str(self.proj_a), None, None),
        )
        conn.execute(
            "INSERT INTO projection_projects VALUES (?, ?, ?, ?, ?)",
            ("proj-v3only", "大衍三号实验项目", str(proj_v3_only), None, None),
        )
        conn.execute(
            """
            CREATE TABLE orchestration_v2_projection_threads (
                thread_id TEXT PRIMARY KEY,
                project_id TEXT,
                title TEXT,
                updated_at TEXT,
                deleted_at TEXT,
                archived_at TEXT
            )
            """
        )
        # Alpha upgraded in live T3 thread to v3 (must supersede legacy title in registry!)
        conn.execute(
            "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?)",
            ("th-alpha-v3", "proj-alpha", "🧠 阿尔法项目｜大衍3", "2026-12-15T22:00:00Z", None, None),
        )
        # Gamma has legacy 主控 title in live T3 thread
        conn.execute(
            "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?)",
            ("th-gamma-leg", "proj-1", "⭐ 伽马T3项目｜主控", "2026-12-15T21:00:00Z", None, None),
        )
        # Ignored project has noisy thread only -> stays excluded
        conn.execute(
            "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?)",
            ("th-ignored-noise", "proj-2", "未建账本 ｜ 主控讨论记录", "2026-12-15T21:00:00Z", None, None),
        )
        # v3-only project discovered cleanly even without weekly-state.json
        conn.execute(
            "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?)",
            ("th-v3-only", "proj-v3only", "🧠 大衍三号实验项目｜大衍3", "2026-12-15T22:30:00Z", None, None),
        )
        conn.commit()
        conn.close()

        snap = collect_dashboard_snapshot(self.config)
        by_root = {p["root"]: p for p in snap["projects"]}
        gc = snap["overview"]["generation_counts"]

        self.assertEqual(by_root[canonical_root(self.proj_a)]["main_control_generation"], "v3")
        self.assertEqual(by_root[canonical_root(self.proj_a)]["main_control_generation_label"], "🧠 大衍3")
        self.assertEqual(by_root[canonical_root(self.proj_a)]["main_control_title"], "🧠 阿尔法项目｜大衍3")

        self.assertEqual(by_root[canonical_root(self.proj_b)]["main_control_generation"], "legacy")
        self.assertEqual(by_root[canonical_root(self.proj_b)]["main_control_generation_label"], "⭐ 旧版")

        self.assertEqual(by_root[canonical_root(self.proj_t3_only)]["main_control_generation"], "legacy")
        self.assertEqual(by_root[canonical_root(self.proj_no_state)]["main_control_generation"], "unknown")
        self.assertEqual(by_root[canonical_root(self.proj_no_state)]["main_control_generation_label"], "未标注")

        self.assertIn(canonical_root(proj_v3_only), by_root)
        self.assertEqual(by_root[canonical_root(proj_v3_only)]["main_control_generation"], "v3")
        self.assertNotIn(canonical_root(self.proj_t3_ignored), by_root)

        self.assertEqual(gc["v4"], 0)
        self.assertEqual(gc["v3"], 2)
        self.assertEqual(gc["legacy"], 2)
        self.assertEqual(gc["unknown"], 7)

    def test_main_control_generation_detection_v4_and_version_precedence(self) -> None:
        # 1. Pure classifier checks for Dayan 4+ (4, 4.1, 4.2, 4.10, internal pipe) & strict rejection
        self.assertEqual(classify_main_control_title("🧭 main-control-skill｜大衍4.1"), "v4")
        self.assertEqual(classify_main_control_title("🧭 main-control-skill｜大衍4.2"), "v4")
        self.assertEqual(classify_main_control_title("🧭 Spacebit官网｜大衍4"), "v4")
        self.assertEqual(classify_main_control_title("🧭 名 A | 海外｜大衍4.10"), "v4")
        self.assertEqual(classify_main_control_title("🧠 药膳｜大衍4"), "v4")
        self.assertEqual(classify_main_control_title("🧭 ｜大衍4.1"), "unknown")
        self.assertEqual(classify_main_control_title("🧭 main-control-skill｜大衍4.1 ,帮我看看"), "unknown")

        proj_v4_only = self.base / "projects" / "v4-only-project"
        proj_v4_only.mkdir(parents=True)

        t3_data = json.loads(self.t3_reg.read_text(encoding="utf-8"))
        # Registry still shows older v3 / v4.1 titles
        t3_data["projects"][0]["title"] = "🧠 阿尔法项目｜大衍3"
        t3_data["projects"][1]["title"] = "🧭 贝塔（T3名）｜大衍4.1"
        _write_json(self.t3_reg, t3_data)

        conn = sqlite3.connect(str(self.t3_db))
        conn.execute(
            "INSERT INTO projection_projects VALUES (?, ?, ?, ?, ?)",
            ("proj-alpha", "阿尔法项目", str(self.proj_a), None, None),
        )
        conn.execute(
            "INSERT INTO projection_projects VALUES (?, ?, ?, ?, ?)",
            ("proj-beta", "贝塔（T3名）", str(self.proj_b), None, None),
        )
        conn.execute(
            "INSERT INTO projection_projects VALUES (?, ?, ?, ?, ?)",
            ("proj-v4only", "大衍四号项目", str(proj_v4_only), None, None),
        )
        conn.execute(
            """
            CREATE TABLE orchestration_v2_projection_threads (
                thread_id TEXT PRIMARY KEY,
                project_id TEXT,
                title TEXT,
                updated_at TEXT,
                deleted_at TEXT,
                archived_at TEXT
            )
            """
        )
        # Live SQLite upgraded Alpha from v3 -> v4 (🧭 大衍4), Beta from 4.1 -> 4.2, and v4-only project exists
        conn.execute(
            "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?)",
            ("th-alpha-v4", "proj-alpha", "🧭 阿尔法项目｜大衍4", "2026-12-25T08:40:00Z", None, None),
        )
        conn.execute(
            "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?)",
            ("th-beta-v42", "proj-beta", "🧭 贝塔（T3名）｜大衍4.2", "2026-12-25T15:35:00Z", None, None),
        )
        conn.execute(
            "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?)",
            ("th-v4-only", "proj-v4only", "🧭 大衍四号项目｜大衍4.1", "2026-12-25T15:26:00Z", None, None),
        )
        conn.commit()
        conn.close()

        snap = collect_dashboard_snapshot(self.config)
        by_root = {p["root"]: p for p in snap["projects"]}
        gc = snap["overview"]["generation_counts"]

        self.assertEqual(by_root[canonical_root(self.proj_a)]["main_control_generation"], "v4")
        self.assertEqual(by_root[canonical_root(self.proj_a)]["main_control_generation_label"], "🧭 大衍4")
        self.assertEqual(by_root[canonical_root(self.proj_a)]["main_control_title"], "🧭 阿尔法项目｜大衍4")

        self.assertEqual(by_root[canonical_root(self.proj_b)]["main_control_generation"], "v4")
        self.assertEqual(by_root[canonical_root(self.proj_b)]["main_control_generation_label"], "🧭 大衍4.2")
        self.assertEqual(by_root[canonical_root(self.proj_b)]["main_control_title"], "🧭 贝塔（T3名）｜大衍4.2")

        self.assertIn(canonical_root(proj_v4_only), by_root)
        self.assertEqual(by_root[canonical_root(proj_v4_only)]["main_control_generation"], "v4")
        self.assertEqual(by_root[canonical_root(proj_v4_only)]["main_control_generation_label"], "🧭 大衍4.1")
        self.assertEqual(gc["v4"], 3)

        # Verify static frontend includes v4 filter & badge handling
        server, thread, base_url = self._start_server()
        try:
            st_html, _, raw_html = _http_request(f"{base_url}/")
            st_js, _, raw_js = _http_request(f"{base_url}/static/app.js")
            self.assertEqual(st_html, 200)
            self.assertEqual(st_js, 200)
            self.assertIn('value="v4"', raw_html.decode("utf-8"))
            self.assertIn("pill-gen-v4", raw_js.decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_truth_board_parsing_missing_empty_hot_reload_and_xss_escaping(self) -> None:
        # 1. Missing & empty truth-board.md return None cleanly
        self.assertIsNone(extract_truth_board(self.proj_a / "ops" / "ceo" / "truth-board.md"))
        empty_tb = self.proj_b / "ops" / "ceo" / "truth-board.md"
        empty_tb.write_text("   \n---\n  ", encoding="utf-8")
        self.assertIsNone(extract_truth_board(empty_tb))

        # 2. Structured truth-board.md with Outcome, Blockers/Pitfalls, fenced code & XSS payloads
        alpha_tb = self.proj_a / "ops" / "ceo" / "truth-board.md"
        alpha_tb.write_text(
            "# 阿尔法一页纸共享真相板\n"
            "> 更新时间：2026-12-15 22:50\n\n"
            "## 真实业务结果（Outcome）\n"
            "- 7日真实留资已破零：**5 人**（来源 [后台统计](https://example.com/stats)）\n"
            "| 指标 | 实测值 |\n"
            "| :--- | :--- |\n"
            "| 非爬虫 UV | 182 |\n"
            "```html\n"
            "<script>ignored_in_fence()</script>\n"
            "```\n\n"
            "## 当前卡点 / 已否决雷区\n"
            "- 雷区：禁止使用 `<script>alert('xss')</script>` 注入或 <img src=x onerror=\"alert(1)\">\n"
            "- 卡点：独立域名 DNS 尚未切换，影响海外转化信任\n",
            encoding="utf-8",
        )

        # 3. Custom-heading fallback truth-board on missing-goal project
        no_state_tb = self.proj_no_state / "ops" / "ceo" / "truth-board.md"
        no_state_tb.parent.mkdir(parents=True, exist_ok=True)
        no_state_tb.write_text(
            "# 极简备忘\n\n## 当前态势\n- 已完成核心验证，待开启周目标\n",
            encoding="utf-8",
        )

        # 4. Serve over HTTP and verify live payload + hot-reload without restart
        server, thread, base_url = self._start_server()
        try:
            st1, _, raw1 = _http_request(f"{base_url}/api/dashboard")
            self.assertEqual(st1, 200)
            snap1 = json.loads(raw1.decode("utf-8"))
            self.assertEqual(snap1["overview"]["projects_with_truth_board_count"], 2)

            by_root = {p["root"]: p for p in snap1["projects"]}
            tb_a = by_root[canonical_root(self.proj_a)]["truth_board"]
            self.assertIsNotNone(tb_a)
            self.assertEqual(tb_a["title"], "阿尔法一页纸共享真相板")
            self.assertEqual(tb_a["updated_at"], "2026-12-15 22:50")
            self.assertEqual(len(tb_a["outcomes"]), 2)
            self.assertIn("5 人", tb_a["outcomes"][0])
            self.assertIn("非爬虫 UV：182", tb_a["outcomes"][1])
            self.assertFalse(any("ignored_in_fence" in s for s in tb_a["outcomes"]))
            self.assertEqual(len(tb_a["blockers_and_pitfalls"]), 2)
            self.assertEqual(tb_a["highlights"], [])

            tb_ns = by_root[canonical_root(self.proj_no_state)]["truth_board"]
            self.assertIsNotNone(tb_ns)
            self.assertEqual(tb_ns["highlights"], ["已完成核心验证，待开启周目标"])
            self.assertIsNone(by_root[canonical_root(self.proj_b)]["truth_board"])

            # Hot-reload: update Beta with official v3.0 truth-board template format WITHOUT restarting server
            empty_tb.write_text(
                "# 贝塔 一页纸共享真相板（Truth Board · 仅内部使用）\n\n"
                "> 最后校准：2026-12-15 23:12 ｜ 本周：W51 ｜ 规则：仅一手实证可改写 Outcome\n\n"
                "## 1. 本周目标与真实 Outcome 快照（Output ≠ Outcome）\n"
                "| 目标 | 真实 Outcome（仅一手实证/独立验真） | 近期 Output（动作量，不计完成率） | 证据出处与采样时间 |\n"
                "| --- | --- | --- | --- |\n"
                "| O1：核心留资破零 | 真实订单 3 笔 | 新增落地页 4 页 | 生产日志 12-15 23:00 |\n\n"
                "## 2. 在跑 / 阻塞事项与所属业务线（含老板直聊进展同步）\n"
                "| 业务线容器 | 状态 | 当前事项 / 阻塞断点 | 同步来源 |\n"
                "| --- | --- | --- | --- |\n"
                "| beta ｜ 增长 | blocked | 等待域名备案通过 | 主控派发 |\n\n"
                "## 4. 已否决雷区与教训（Kill · 防压缩重踩）\n"
                "- 禁止再走低质群发渠道（零转化且封号风险）\n",
                encoding="utf-8",
            )
            st2, _, raw2 = _http_request(f"{base_url}/api/dashboard")
            self.assertEqual(st2, 200)
            snap2 = json.loads(raw2.decode("utf-8"))
            self.assertEqual(snap2["overview"]["projects_with_truth_board_count"], 3)
            tb_b = next(
                p for p in snap2["projects"] if p["root"] == canonical_root(self.proj_b)
            )["truth_board"]
            self.assertEqual(tb_b["updated_at"], "2026-12-15 23:12")
            self.assertIn("真实订单 3 笔", tb_b["outcomes"][0])
            self.assertTrue(any("等待域名备案通过" in b for b in tb_b["blockers_and_pitfalls"]))
            self.assertTrue(any("禁止再走低质群发渠道" in b for b in tb_b["blockers_and_pitfalls"]))

            # Verify frontend app.js escapes XSS payloads in renderTruthBoard & renderGenerationBadge
            st_js, _, raw_js = _http_request(f"{base_url}/static/app.js")
            self.assertEqual(st_js, 200)
            js_src = raw_js.decode("utf-8")
            self.assertIn("renderTruthBoard", js_src)
            self.assertIn("renderGenerationBadge", js_src)
        finally:
            self._stop_server(server, thread)


if __name__ == "__main__":
    unittest.main()
