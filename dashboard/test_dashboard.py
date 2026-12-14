#!/usr/bin/env python3
"""Focused unit & HTTP integration tests for the weekly goals dashboard."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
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
    collect_dashboard_snapshot,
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
        self.assertEqual(ov["proactive_enabled_count"], 10)
        self.assertEqual(ov["proactive_paused_count"], 0)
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
        self.assertTrue(alpha["proactive_enabled"])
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

    def test_proactive_toggle_atomic_persistence_reload_and_validation(self) -> None:
        server, thread, base_url = self._start_server()
        try:
            # 1. Pause Alpha via POST /api/proactive (with trailing slash to verify canonicalization)
            payload = json.dumps(
                {"project_root": str(self.proj_a) + "/", "proactive_enabled": False}
            ).encode("utf-8")
            st, _, raw = _http_request(
                f"{base_url}/api/proactive",
                method="POST",
                body=payload,
                headers={
                    "Content-Type": "application/json",
                    "Origin": base_url,
                },
            )
            self.assertEqual(st, 200)
            resp = json.loads(raw.decode("utf-8"))
            self.assertTrue(resp["ok"])
            self.assertFalse(resp["project"]["proactive_enabled"])
            self.assertEqual(resp["project"]["proactive_source"], "explicit")
            self.assertEqual(resp["overview"]["proactive_paused_count"], 1)
            self.assertEqual(resp["overview"]["proactive_enabled_count"], 9)

            # Verify frozen schema on disk & no stray temp files
            self.assertTrue(self.proactive_cfg.exists())
            disk = json.loads(self.proactive_cfg.read_text(encoding="utf-8"))
            self.assertEqual(disk["version"], 1)
            self.assertTrue(disk["updated_at"])
            canon_a = canonical_root(self.proj_a)
            self.assertIn(canon_a, disk["projects"])
            entry_a = disk["projects"][canon_a]
            self.assertEqual(entry_a["project_name"], "阿尔法项目")
            self.assertIs(entry_a["proactive_enabled"], False)
            self.assertEqual(entry_a["updated_by"], "goals-dashboard")
            self.assertTrue(entry_a["updated_at"])
            stray_tmps = list(self.proactive_cfg.parent.glob("*.tmp"))
            self.assertEqual(stray_tmps, [])

            # 2. Reload via GET /api/dashboard -> paused state persists & weekly goals remain visible
            st_get, _, raw_get = _http_request(f"{base_url}/api/dashboard")
            self.assertEqual(st_get, 200)
            snap = json.loads(raw_get.decode("utf-8"))
            alpha = next(p for p in snap["projects"] if p["root"] == canon_a)
            self.assertFalse(alpha["proactive_enabled"])
            self.assertEqual(alpha["proactive_source"], "explicit")
            self.assertEqual(alpha["weighted_completion_rate"], 70.0)
            self.assertEqual(len(alpha["objectives"]), 2)

            # 3. Symlink path for Beta resolves via os.path.realpath and preserves Alpha's entry
            beta_link = self.base / "beta-symlink"
            beta_link.symlink_to(self.proj_b)
            st_b, _, _ = _http_request(
                f"{base_url}/api/proactive",
                method="POST",
                body=json.dumps({"project_root": str(beta_link), "proactive_enabled": False}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_b, 200)
            disk2 = json.loads(self.proactive_cfg.read_text(encoding="utf-8"))
            self.assertIn(canon_a, disk2["projects"])
            self.assertIn(canonical_root(self.proj_b), disk2["projects"])

            # 4. Toggle Alpha back ON
            st_on, _, raw_on = _http_request(
                f"{base_url}/api/proactive",
                method="POST",
                body=json.dumps({"project_root": canon_a, "proactive_enabled": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_on, 200)
            resp_on = json.loads(raw_on.decode("utf-8"))
            self.assertTrue(resp_on["project"]["proactive_enabled"])
            self.assertEqual(resp_on["project"]["proactive_source"], "explicit")

            # 5. Reject unmanaged path -> 403 and file untouched
            before_text = self.proactive_cfg.read_text(encoding="utf-8")
            st_unmanaged, _, raw_unmanaged = _http_request(
                f"{base_url}/api/proactive",
                method="POST",
                body=json.dumps(
                    {"project_root": str(self.base / "unmanaged-dir"), "proactive_enabled": False}
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_unmanaged, 403)
            self.assertEqual(json.loads(raw_unmanaged.decode("utf-8"))["code"], "unmanaged_project")
            self.assertEqual(self.proactive_cfg.read_text(encoding="utf-8"), before_text)

            # 6. Reject non-boolean proactive_enabled -> 400
            st_bad_bool, _, _ = _http_request(
                f"{base_url}/api/proactive",
                method="POST",
                body=json.dumps({"project_root": canon_a, "proactive_enabled": "false"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_bad_bool, 400)

            # 7. Reject malformed JSON -> 400
            st_bad_json, _, _ = _http_request(
                f"{base_url}/api/proactive",
                method="POST",
                body=b"{not-json",
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_bad_json, 400)

            # 8. Reject cross-origin Origin -> 403
            st_origin, _, _ = _http_request(
                f"{base_url}/api/proactive",
                method="POST",
                body=json.dumps({"project_root": canon_a, "proactive_enabled": False}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Origin": "https://evil.example",
                },
            )
            self.assertEqual(st_origin, 403)
        finally:
            self._stop_server(server, thread)

        # 9. Verify fresh collector / restart preserves persisted state
        snap_after = collect_dashboard_snapshot(self.config)
        by_root = {p["root"]: p for p in snap_after["projects"]}
        self.assertTrue(by_root[canonical_root(self.proj_a)]["proactive_enabled"])
        self.assertEqual(by_root[canonical_root(self.proj_a)]["proactive_source"], "explicit")
        self.assertFalse(by_root[canonical_root(self.proj_b)]["proactive_enabled"])
        self.assertEqual(by_root[canonical_root(self.proj_b)]["proactive_source"], "explicit")

        # 10. End-to-end interoperability with dsh/scripts/ceo_progress_calc.py (T-261214-06)
        calc_script = Path(__file__).resolve().parent.parent / "dsh" / "scripts" / "ceo_progress_calc.py"
        proc = subprocess.run(
            [
                sys.executable,
                str(calc_script),
                "--state",
                str(self.proj_b / "ops" / "ceo" / "weekly-state.json"),
                "--proactive-config",
                str(self.proactive_cfg),
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        calc_summary = json.loads(proc.stdout)
        self.assertFalse(calc_summary["proactive_enabled"])
        self.assertEqual(calc_summary["proactive_source"], "explicit")
        self.assertEqual(calc_summary["recommended_cadence_tier"], "paused")
        self.assertFalse(calc_summary["should_proactively_wake"])
        self.assertEqual(calc_summary["weighted_completion_rate"], 25.0)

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
            self.assertEqual(snap["overview"]["proactive_enabled_count"], 10)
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


if __name__ == "__main__":
    unittest.main()
