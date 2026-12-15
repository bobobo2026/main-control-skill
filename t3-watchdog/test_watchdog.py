#!/usr/bin/env python3
"""
test_watchdog.py — t3-watchdog 全链路单元测试与防风暴熔断回归套件
使用隔离临时 SQLite 模拟 statev2.sqlite，覆盖：
1. 瞬态超时 (STREAM_IDLE_TIMEOUT) -> 20s 冷却后自动续跑 1 次 -> 续跑成功后随 P1 汇流简报一并呈报主控
2. 连续第 2 次超时断连 -> 单线程熔断停止自动续跑 -> 立即推 macOS + 飞书 + P0 异常上报主控
3. 非瞬态错误 (retryable=false, User location is not supported) -> 0 次重试，直接 P0 告警
4. Provider recovered 自愈项 & 已手动点重试切入 running 的线程 -> 静默忽略/安全跳过不打断
5. 多专线并发完结 All-Settled 栅栏 -> B 仍在 running 时暂缓，B 完结且静默满 90s 后合并为 1 条简报唤醒主控
6. 防死循环门禁 -> 忽略秘书线程自身、忽略主控 completed 事件、忽略主人手敲轮次，强制执行连续自动接力上限
7. 全局断网熔断 -> 5 分钟内 ≥3 个不同线程报错，立即撤回待发重试、合并发送 1 条全局告警并暂停重试 10 分钟
"""

import contextlib
import datetime as dt
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from t3_watchdog import (
    Notifier,
    T3WatchdogEngine,
    canonical_project_root,
    classify_error_item,
    detect_blocked_reply,
    extract_deliverable_links,
    extract_deliverable_summary,
    has_explicit_relay_marker,
    inspect_weekly_goal_state,
)


class FakeClock:
    def __init__(self, initial: float = 1_797_227_000.0):
        self.t = initial

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> float:
        self.t += seconds
        return self.t


class RecordingNotifier(Notifier):
    def __init__(self, config: Dict[str, Any], runtime_dir: Path, hub_tid: str = "thread:hub:01"):
        import logging
        super().__init__(config, runtime_dir, logging.getLogger("test-watchdog"))
        self.hub_tid = hub_tid
        self.macos_calls: List[Dict[str, Any]] = []
        self.feishu_calls: List[Dict[str, Any]] = []
        self.webhook_calls: List[Dict[str, Any]] = []

    def load_webhook_credentials(self) -> Optional[Tuple[str, str, Optional[str]]]:
        return ("https://relay.t3.codes/v1/hooks/mock", "mocksecret", self.hub_tid)

    def send_macos(self, title: str, subtitle: str, message: str, sound: bool = False) -> bool:
        self.macos_calls.append({"title": title, "subtitle": subtitle, "message": message, "sound": sound})
        return True

    def send_feishu(self, markdown_text: str, idempotency_key: str) -> bool:
        self.feishu_calls.append({"markdown": markdown_text, "idem": idempotency_key})
        return True

    def post_webhook(self, action: str, batch_id: str, coalesce_key: str, payload_obj: Dict[str, Any]) -> Tuple[bool, str]:
        self.webhook_calls.append(
            {
                "action": action,
                "batch_id": batch_id,
                "coalesce_key": coalesce_key,
                "payload": payload_obj,
            }
        )
        return True, '{"deliveryId":"mock"}'


class WatchdogTestFixture:
    def __init__(self, tmp_dir: Path):
        self.userdata = tmp_dir / "userdata"
        self.runtime = tmp_dir / "runtime"
        self.userdata.mkdir(parents=True)
        self.runtime.mkdir(parents=True)
        (self.userdata / "environment-id").write_text("env-test-001", encoding="utf-8")
        self.db_path = self.userdata / "statev2.sqlite"
        self.seq = 0
        self._init_schema()

    def _init_schema(self) -> None:
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE projection_projects (
                project_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                workspace_root TEXT NOT NULL,
                deleted_at TEXT
            );
            CREATE TABLE orchestration_v2_projection_threads (
                thread_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                title TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                archived_at TEXT,
                deleted_at TEXT
            );
            CREATE TABLE orchestration_v2_projection_runs (
                run_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                ordinal INTEGER NOT NULL,
                provider TEXT NOT NULL,
                status TEXT NOT NULL,
                requested_at TEXT NOT NULL,
                completed_at TEXT,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE orchestration_v2_projection_messages (
                message_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                role TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE orchestration_v2_projection_turn_items (
                turn_item_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                run_id TEXT,
                ordinal INTEGER NOT NULL,
                type TEXT NOT NULL,
                status TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE orchestration_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                stream_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE scheduled_tasks (
                task_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                thread_id TEXT
            );
            CREATE TABLE orchestration_v2_projection_runtime_requests (
                runtime_request_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                node_id TEXT,
                provider_turn_id TEXT,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                resolved_at TEXT,
                payload_json TEXT NOT NULL
            );
            """
        )
        conn.commit()
        conn.close()

    def add_project(self, pid: str, title: str, root: str = "/tmp/proj") -> None:
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "INSERT INTO projection_projects (project_id, title, workspace_root) VALUES (?, ?, ?)",
                (pid, title, root),
            )

    def add_thread(self, tid: str, pid: str, title: str) -> None:
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads (thread_id, project_id, title, updated_at) VALUES (?, ?, ?, ?)",
                (tid, pid, title, "2026-12-14T06:00:00Z"),
            )

    def emit_run(
        self,
        tid: str,
        ordinal: int,
        status: str,
        origin: str = "mcp",
        prompt_text: str = "任务编号：T-261214-09 请执行任务",
        assistant_text: Optional[str] = None,
        error_failure: Optional[Dict[str, Any]] = None,
        error_item_status: str = "failed",
        error_title: str = "Provider error",
        duration_sec: int = 1200,
        completed_at: Optional[str] = None,
        waiting_for_input: bool = False,
    ) -> str:
        run_id = f"run:{tid}:{ordinal}"
        if origin == "mcp":
            umid = f"message:mcp:ceo:thread-send:{tid}-{ordinal}"
            created_by = "agent"
        elif origin == "user":
            umid = f"uuid-user-{tid}-{ordinal}"
            created_by = "user"
        elif origin == "bg":
            umid = f"message:thread:{tid}:ordinal:1:bg-{ordinal}"
            created_by = "agent"
        else:
            umid = f"scheduled-task-message:{tid}:{ordinal}"
            created_by = "agent"

        req_at = "2026-12-14T05:25:50Z"
        comp_at = (completed_at or "2026-12-14T05:45:50Z") if status not in ("running", "waiting") else None
        run_payload: Dict[str, Any] = {
            "id": run_id,
            "threadId": tid,
            "ordinal": ordinal,
            "status": status,
            "userMessageId": umid,
            "requestedAt": req_at,
            "startedAt": req_at,
            "completedAt": comp_at,
        }
        if waiting_for_input:
            run_payload["waitingForInput"] = True

        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "INSERT OR REPLACE INTO orchestration_v2_projection_messages VALUES (?, ?, 'user', ?)",
                (umid, tid, json.dumps({"createdBy": created_by, "text": prompt_text}, ensure_ascii=False)),
            )
            conn.execute(
                "INSERT OR REPLACE INTO orchestration_v2_projection_runs VALUES (?, ?, ?, 'antigravity', ?, ?, ?, ?)",
                (run_id, tid, ordinal, status, req_at, comp_at, json.dumps(run_payload, ensure_ascii=False)),
            )
            if assistant_text is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO orchestration_v2_projection_turn_items VALUES (?, ?, ?, ?, 'assistant_message', 'completed', ?, ?)",
                    (
                        f"item:msg:{run_id}",
                        tid,
                        run_id,
                        ordinal * 100 + 1,
                        "2026-12-14T05:45:49Z",
                        json.dumps({"text": assistant_text}, ensure_ascii=False),
                    ),
                )
            if error_failure is not None:
                err_item = {
                    "id": f"item:err:{run_id}",
                    "status": error_item_status,
                    "title": error_title,
                    "type": "error",
                    "failure": error_failure,
                }
                conn.execute(
                    "INSERT OR REPLACE INTO orchestration_v2_projection_turn_items VALUES (?, ?, ?, ?, 'error', ?, ?, ?)",
                    (
                        f"item:err:{run_id}",
                        tid,
                        run_id,
                        ordinal * 100 + 2,
                        error_item_status,
                        "2026-12-14T05:45:50Z",
                        json.dumps(err_item, ensure_ascii=False),
                    ),
                )

            ev_type = "run.created" if (status == "running" and not waiting_for_input) else "run.updated"
            self.seq += 1
            conn.execute(
                "INSERT INTO orchestration_events (event_id, stream_id, event_type, occurred_at, payload_json) VALUES (?, ?, ?, ?, ?)",
                (f"ev-{self.seq}", tid, ev_type, "2026-12-14T05:45:50Z", json.dumps(run_payload, ensure_ascii=False)),
            )
            # 模拟真实 T3 checkpoint 后重复写入第 2 条相同终态的 run.updated 事件（测试幂等去重）
            if status in ("failed", "completed"):
                self.seq += 1
                conn.execute(
                    "INSERT INTO orchestration_events (event_id, stream_id, event_type, occurred_at, payload_json) VALUES (?, ?, ?, ?, ?)",
                    (f"ev-{self.seq}", tid, "run.updated", "2026-12-14T05:45:51Z", json.dumps(run_payload, ensure_ascii=False)),
                )
        return run_id


class TestT3Watchdog(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.proj_dir = Path(self.tmp.name) / "proj-cn"
        self.proj_dir.mkdir(parents=True, exist_ok=True)
        self.fx = WatchdogTestFixture(Path(self.tmp.name))
        self.clock = FakeClock()
        self.fx.add_project("proj-cn", "Claude视频中国风", str(self.proj_dir))
        self.fx.add_thread("ceo-cn", "proj-cn", "⭐ Claude视频中国风｜大衍")
        self.fx.add_thread("worker-ze", "proj-cn", "专线 · 泽（中国风 · 历史人文）")
        self.fx.add_thread("worker-x", "proj-cn", "专线 · X 实操长文")
        self.fx.add_thread("thread:hub:01", "proj-cn", "🏛️ 全局异常与回执收发秘书")

        self.deliverables_path = Path(self.tmp.name) / "recent-deliverables.json"
        self.proactive_path = Path(self.tmp.name) / "project-proactive-controls.json"
        self.cfg = {
            "t3_userdata_dir": str(self.fx.userdata),
            "runtime_dir": str(self.fx.runtime),
            "t3_registry_path": str(Path(self.tmp.name) / "nonexistent-reg.json"),
            "proactive_controls_path": str(self.proactive_path),
            "deliverables_path": str(self.deliverables_path),
            "retry_cooldown_seconds": 20,
            "all_settled_quiet_seconds": 90,
            "max_batch_wait_seconds": 600,
            "max_auto_retries_per_incident": 1,
            "max_consecutive_ceo_relays": 3,
        }
        self.notifier = RecordingNotifier(self.cfg, self.fx.runtime)
        self.engine = T3WatchdogEngine(self.cfg, notifier=self.notifier, now_fn=self.clock)
        self.engine.poll_once()  # 初始化游标到 0

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_transient_timeout_auto_heals_then_merges_into_ceo_brief(self) -> None:
        # 1. 显式声明接力的专线·泽发生 STREAM_IDLE_TIMEOUT (瞬态可重试)
        run6 = self.fx.emit_run(
            "worker-ze",
            ordinal=6,
            status="failed",
            origin="mcp",
            prompt_text="任务编号：T-261214-01\n[接力回执：relay]\n请制作圣约翰成片",
            error_failure={
                "class": "transport_error",
                "code": "STREAM_IDLE_TIMEOUT",
                "retryable": True,
                "message": "Antigravity timed out waiting for a response from the server. Retry this turn.",
            },
        )
        self.engine.poll_once()
        # 冷却期内尚未发 webhook，但已入待重试队列且不惊动飞书或主控
        self.assertEqual(len(self.notifier.webhook_calls), 0)
        self.assertEqual(len(self.notifier.feishu_calls), 0)
        self.assertIn("worker-ze", self.engine.state["pending_retries"])

        # 2. 推进 21 秒冷却到期 -> 发出 1 次 auto_retry Webhook
        self.clock.advance(21)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        wh1 = self.notifier.webhook_calls[0]
        self.assertEqual(wh1["action"], "auto_retry")
        self.assertEqual(wh1["payload"]["expected_failed_run_id"], run6)
        self.assertEqual(len(self.notifier.feishu_calls), 0)

        # 3. 续跑轮次 ordinal 7（由秘书线程派发固定续跑语，不含原任务号与 relay 标记）成功完结，且穿透后台子任务唤醒 ordinal 8
        self.fx.emit_run(
            "worker-ze",
            ordinal=7,
            status="completed",
            origin="mcp",
            prompt_text="[t3-watchdog 自动续跑 | retry-1] 上一轮因上游连接超时或瞬态断流中断",
            assistant_text="阶段一完成",
        )
        self.fx.emit_run(
            "worker-ze",
            ordinal=8,
            status="completed",
            origin="bg",
            assistant_text="圣约翰旧址成片与字幕校验已全部收口交付，详见 [成片清单](https://my.feishu.cn/docx/StJohn01)。",
        )
        self.engine.poll_once()
        # 静默未满 90s 前暂不发主控简报
        self.assertEqual(len(self.notifier.webhook_calls), 1)

        # 4. 推进 91s All-Settled 栅栏放行 -> 打包呈报 1 条显式接力简报给 CEO，且附带自愈记录 + 落盘 recent-deliverables
        self.clock.advance(91)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 2)
        wh2 = self.notifier.webhook_calls[1]
        self.assertEqual(wh2["action"], "deliver_brief")
        self.assertEqual(wh2["payload"]["ceo_thread_id"], "ceo-cn")
        self.assertEqual(wh2["payload"]["trigger_reason"], "relay_complete")
        brief = wh2["payload"]["brief_markdown"]
        self.assertIn("T-261214-01", brief)
        self.assertIn("STREAM_IDLE_TIMEOUT", brief)
        self.assertIn("自动唤醒续跑自愈 1 次", brief)
        self.assertIn("圣约翰旧址成片与字幕校验已全部收口交付", brief)

        deliv = json.loads(self.deliverables_path.read_text(encoding="utf-8"))
        proj_key = canonical_project_root(str(self.proj_dir))
        self.assertIn(proj_key, deliv["projects"])
        self.assertEqual(deliv["projects"][proj_key][0]["task_id"], "T-261214-01")
        self.assertEqual(deliv["projects"][proj_key][0]["links"][0]["url"], "https://my.feishu.cn/docx/StJohn01")

    def test_second_consecutive_timeout_trips_breaker_and_alerts_human_and_ceo(self) -> None:
        err = {
            "class": "transport_error",
            "code": "STREAM_IDLE_TIMEOUT",
            "retryable": True,
            "message": "Antigravity timed out waiting for a response from the server.",
        }
        self.fx.emit_run("worker-ze", ordinal=1, status="failed", origin="mcp", error_failure=err)
        self.engine.poll_once()
        self.clock.advance(21)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)  # 第 1 次自动续跑

        # 续跑后的第 2 轮再次超时失败 -> 触发单线程熔断，禁止第 2 次自动重试，立即发飞书 + 上报主控
        self.fx.emit_run("worker-ze", ordinal=2, status="failed", origin="mcp", error_failure=err)
        self.engine.poll_once()
        self.assertNotIn("worker-ze", self.engine.state["pending_retries"])
        self.assertEqual(len(self.notifier.feishu_calls), 1)
        self.assertIn("自动续跑已达上限", self.notifier.feishu_calls[0]["markdown"])

        # 16s 急诊合并窗后上报 CEO
        self.clock.advance(16)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 2)
        self.assertEqual(self.notifier.webhook_calls[1]["action"], "deliver_brief")
        self.assertEqual(self.notifier.webhook_calls[1]["payload"]["trigger_reason"], "error_exhausted")
        self.assertIn("异常升级与阶段汇流简报", self.notifier.webhook_calls[1]["payload"]["brief_markdown"])

    def test_fatal_non_retryable_never_retries_and_skips_already_running_thread(self) -> None:
        # 场景 A: retryable=False (地区不支持) -> 0 次重试，立刻飞书告警
        self.fx.emit_run(
            "worker-x",
            ordinal=1,
            status="failed",
            origin="mcp",
            error_failure={
                "class": "provider_error",
                "code": "OFAILED_PRECONDITION",
                "retryable": False,
                "message": "User location is not supported for the API use.",
            },
        )
        self.engine.poll_once()
        self.assertEqual(len(self.engine.state["pending_retries"]), 0)
        self.assertEqual(len(self.notifier.feishu_calls), 1)
        self.assertIn("代理/网络出口地区", self.notifier.feishu_calls[0]["markdown"])

        # 场景 B: 瞬态报错入队后，主人在 10s 内手动点了 Retry (ordinal 2 running) -> 自动取消待发续跑
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="failed",
            origin="mcp",
            error_failure={"class": "transport_error", "code": "STREAM_IDLE_TIMEOUT", "retryable": True, "message": "timed out"},
        )
        self.engine.poll_once()
        self.assertIn("worker-ze", self.engine.state["pending_retries"])
        self.clock.advance(5)
        self.fx.emit_run("worker-ze", ordinal=2, status="running", origin="user", prompt_text="继续")
        self.engine.poll_once()
        self.assertNotIn("worker-ze", self.engine.state["pending_retries"])
        self.clock.advance(30)
        self.engine.poll_once()
        auto_retries = [c for c in self.notifier.webhook_calls if c["action"] == "auto_retry"]
        self.assertEqual(len(auto_retries), 0)

    def test_all_settled_fence_batches_multiple_workers_and_prevents_loops(self) -> None:
        # 主控自身完结、秘书线程完结、主人手敲对话完结 -> 全部不得进入 P1 汇流桶！
        self.fx.emit_run("ceo-cn", ordinal=1, status="completed", origin="user", assistant_text="已派发两条专线")
        self.fx.emit_run("thread:hub:01", ordinal=1, status="completed", origin="sched", assistant_text="PONG")
        self.fx.emit_run("worker-ze", ordinal=1, status="completed", origin="user", assistant_text="回答主人单聊问题")
        self.engine.poll_once()
        self.assertEqual(len(self.engine.state["project_buckets"]), 0)

        # 两条 MCP 显式接力专线并行：泽先完结，X 仍在 running -> 满 95s 也不提前打扰主控（等 All-Settled）
        self.fx.emit_run("worker-x", ordinal=2, status="running", origin="mcp", prompt_text="任务编号：T-261214-10 [接力回执：relay] 写长文")
        self.fx.emit_run("worker-ze", ordinal=2, status="completed", origin="mcp", prompt_text="任务编号：T-261214-10 [接力回执：relay] 写初稿", assistant_text="专线泽初稿完成")
        self.engine.poll_once()
        self.clock.advance(95)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

        # X 也完结（测试另一种显式语法 回调模式：relay）-> 再静默 91s 后合并 2 条成果一次性呈报 CEO！
        self.fx.emit_run("worker-x", ordinal=2, status="completed", origin="mcp", prompt_text="任务编号：T-261214-10\n回调模式：relay\n写长文", assistant_text="专线X长文完成")
        self.engine.poll_once()
        self.clock.advance(91)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        self.assertEqual(self.notifier.webhook_calls[0]["payload"]["trigger_reason"], "relay_complete")
        brief = self.notifier.webhook_calls[0]["payload"]["brief_markdown"]
        self.assertIn("已完结收口容器（2 条）", brief)
        self.assertIn("专线泽初稿完成", brief)
        self.assertIn("专线X长文完成", brief)

    def test_global_outage_circuit_breaker_merges_alerts_and_stops_retries(self) -> None:
        self.fx.add_thread("worker-3", "proj-cn", "专线 · 三号")
        err = {"class": "transport_error", "code": "STREAM_IDLE_TIMEOUT", "retryable": True, "message": "timed out"}
        self.fx.emit_run("worker-ze", ordinal=1, status="failed", origin="mcp", error_failure=err)
        self.fx.emit_run("worker-x", ordinal=1, status="failed", origin="mcp", error_failure=err)
        self.fx.emit_run("worker-3", ordinal=1, status="failed", origin="mcp", error_failure=err)
        self.engine.poll_once()

        # 3 个不同线程在 5 分钟内同时报错 -> 触发全局断网熔断，待发重试队列被清空，且只发 1 条全局飞书熔断告警
        self.assertEqual(len(self.engine.state["pending_retries"]), 0)
        self.assertEqual(self.engine.state["stats"]["global_outages_tripped"], 1)
        self.assertEqual(len(self.notifier.feishu_calls), 1)
        self.assertIn("全局上游/网络异常熔断", self.notifier.feishu_calls[0]["markdown"])

    def test_relay_cap_prevents_runaway_and_resets_on_human_message(self) -> None:
        # Provider recovered 不得误报
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="failed",
            origin="mcp",
            error_failure={"class": "provider_error", "code": "NOT_FOUND", "retryable": True, "message": "recovered"},
            error_item_status="completed",
            error_title="Provider recovered",
        )
        self.engine.poll_once()
        self.assertEqual(len(self.engine.state["pending_retries"]), 0)
        self.assertEqual(len(self.notifier.feishu_calls), 0)

        # 连续 3 棒显式接力自动唤醒 CEO 正常放行，第 4 棒触发无人值守防自嗨上限被拦截，主人发言后恢复
        for step in range(1, 5):
            self.fx.emit_run(
                "worker-ze",
                ordinal=step + 1,
                status="completed",
                origin="mcp",
                prompt_text=f"任务编号：T-261214-2{step} [接力回执：relay] 执行第{step}棒",
                assistant_text=f"第{step}棒成果",
            )
            self.engine.poll_once()
            self.clock.advance(95)
            self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 3)

        # 主人在该项目发了一条消息 -> 重置连续自动接力计数
        self.fx.emit_run("ceo-cn", ordinal=10, status="running", origin="user", prompt_text="继续推进下一阶段")
        self.fx.emit_run("ceo-cn", ordinal=10, status="completed", origin="user", assistant_text="好的")
        self.fx.emit_run(
            "worker-ze",
            ordinal=10,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261214-29 [接力回执：relay] 重置后接力",
            assistant_text="重置后新一棒成果",
        )
        self.engine.poll_once()
        self.clock.advance(95)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 4)

        # 验证实时 HTML 看板与 live-snapshot.js 原子导出且不含敏感密钥
        html_path = self.engine.export_dashboard(force=True)
        self.assertIsNotNone(html_path)
        self.assertTrue(html_path.is_file())
        js_path = self.fx.runtime / "live-snapshot.js"
        self.assertTrue(js_path.is_file())
        html_text = html_path.read_text(encoding="utf-8")
        self.assertIn("Claude视频中国风", html_text)
        self.assertNotIn("mocksecret", html_text)
        self.assertNotIn("relay.t3.codes/v1/hooks/mock", html_text)


    def test_is_ceo_title_supports_dayan_and_legacy_titles(self) -> None:
        from t3_watchdog import is_ceo_title

        self.assertTrue(is_ceo_title("⭐ Claude视频中国风｜大衍"))
        self.assertTrue(is_ceo_title("⭐ Spacebit官网｜大衍"))
        self.assertTrue(is_ceo_title("⭐ 星图｜主控"))
        self.assertTrue(is_ceo_title("⭐👑 星图｜主控"))
        self.assertFalse(is_ceo_title("星图 ｜ 大盘与遥测引擎"))
        self.assertFalse(is_ceo_title("🏛️ 全局异常与回执收发秘书"))

    def test_terminal_single_baton_silently_records_deliverable_without_waking_ceo(self) -> None:
        # 通过环境变量 MAIN_CONTROL_DELIVERABLES_PATH 覆盖落盘路径
        env_deliv = Path(self.tmp.name) / "env-deliverables.json"
        old_env = os.environ.get("MAIN_CONTROL_DELIVERABLES_PATH")
        os.environ["MAIN_CONTROL_DELIVERABLES_PATH"] = str(env_deliv)
        try:
            cfg = dict(self.cfg)
            cfg.pop("deliverables_path", None)
            eng = T3WatchdogEngine(cfg, notifier=self.notifier, now_fn=self.clock)
            eng.poll_once()

            reply = (
                "已完成「商业报价方案」定稿并提交 PR，核心接口全绿。\n\n"
                "- 飞书交付：[二期商业报价方案](https://my.feishu.cn/docx/AyrQdmahFoNMPPxEtY7c7NIjnlX)\n"
                "- 代码审查：https://github.com/acme/demo-app/pull/128\n"
                "- 噪音过滤样本：![图](https://raw.githubusercontent.com/acme/demo-app/main/a.png) "
                "https://img.shields.io/badge/build-passing-green "
                "https://spacebit.cn/admin#token=<TOKEN> "
                "https://localhost:3000/test "
                "https://relay.t3.codes/v1/hooks/secret\n"
            )
            self.fx.emit_run(
                "worker-ze",
                ordinal=2,
                status="completed",
                origin="mcp",
                prompt_text="任务编号：T-261214-08 请产出商业报价方案并提 PR（默认单棒无需回调）",
                assistant_text=reply,
                completed_at="2026-12-14T10:15:00Z",
            )
            eng.poll_once()
            self.clock.advance(120)
            eng.poll_once()

            # 1. 单棒完工静默过滤闸生效：绝不唤醒主控 LLM，不入 project_buckets
            self.assertEqual(len(self.notifier.webhook_calls), 0)
            self.assertEqual(len(eng.state["project_buckets"]), 0)
            self.assertEqual(eng.state["stats"]["silent_completions_recorded"], 1)

            # 2. 校验 recent-deliverables.json 冻结 Schema 与链接去噪
            self.assertTrue(env_deliv.is_file())
            doc = json.loads(env_deliv.read_text(encoding="utf-8"))
            self.assertEqual(doc["version"], 1)
            self.assertTrue(doc["updated_at"])
            canon_key = canonical_project_root(str(self.proj_dir))
            self.assertIn(canon_key, doc["projects"])
            items = doc["projects"][canon_key]
            self.assertEqual(len(items), 1)
            item = items[0]
            self.assertEqual(item["thread_id"], "worker-ze")
            self.assertEqual(item["thread_title"], "专线 · 泽（中国风 · 历史人文）")
            self.assertEqual(item["thread_link"], "t3-thread://v2/env-test-001/worker-ze")
            self.assertEqual(item["task_id"], "T-261214-08")
            self.assertLessEqual(len(item["summary"]), 140)
            self.assertIn("商业报价方案", item["summary"])
            self.assertTrue(item["completed_at"])
            self.assertEqual(
                item["links"],
                [
                    {"label": "二期商业报价方案", "url": "https://my.feishu.cn/docx/AyrQdmahFoNMPPxEtY7c7NIjnlX"},
                    {"label": "PR #128 (demo-app)", "url": "https://github.com/acme/demo-app/pull/128"},
                ],
            )
        finally:
            if old_env is None:
                os.environ.pop("MAIN_CONTROL_DELIVERABLES_PATH", None)
            else:
                os.environ["MAIN_CONTROL_DELIVERABLES_PATH"] = old_env

    def test_terminal_auto_heal_completes_silently_without_waking_ceo(self) -> None:
        # 无 relay 标记的单棒任务中途遇超时自愈成功后，应静默落盘而不唤醒主控
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="failed",
            origin="mcp",
            prompt_text="任务编号：T-261214-31 请完成单棒渲染",
            error_failure={"class": "transport_error", "code": "STREAM_IDLE_TIMEOUT", "retryable": True, "message": "timed out"},
        )
        self.engine.poll_once()
        self.clock.advance(21)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        self.assertEqual(self.notifier.webhook_calls[0]["action"], "auto_retry")

        self.fx.emit_run(
            "worker-ze",
            ordinal=2,
            status="completed",
            origin="mcp",
            prompt_text="[t3-watchdog 自动续跑 | retry-1] 请从中断处继续",
            assistant_text="渲染已自愈并完成导出：https://spacebit.cn/matrix-demo/v2/",
            completed_at="2026-12-14T10:30:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(120)
        self.engine.poll_once()
        # 仅有前面那 1 次 auto_retry，未触发 deliver_brief 唤醒主控
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        doc = json.loads(self.deliverables_path.read_text(encoding="utf-8"))
        rec = doc["projects"][canonical_project_root(str(self.proj_dir))][0]
        self.assertEqual(rec["task_id"], "T-261214-31")
        self.assertEqual(rec["links"][0]["url"], "https://spacebit.cn/matrix-demo/v2/")

    def test_proactive_disabled_suppresses_relay_but_allows_failure_escalation(self) -> None:
        # 写入 proactive_enabled: false（附带尾部斜杠验证路径归一）
        self.proactive_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "projects": {
                        str(self.proj_dir) + "/": {
                            "project_name": "Claude视频中国风",
                            "proactive_enabled": False,
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # 1. 非异常显式 [接力回执：relay] 完工：应被 proactive_enabled=false 静默抑制，但仍落盘最近交付
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261214-41 [接力回执：relay] 第一棒分析",
            assistant_text="第一棒分析已完成并沉淀至 https://my.feishu.cn/wiki/Wiki001",
            completed_at="2026-12-14T11:00:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(120)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)
        self.assertEqual(self.engine.state["stats"]["proactive_suppressed_relays"], 1)
        doc = json.loads(self.deliverables_path.read_text(encoding="utf-8"))
        self.assertEqual(doc["projects"][canonical_project_root(str(self.proj_dir))][0]["task_id"], "T-261214-41")

        # 2. 即使 proactive_enabled=false，不可重试异常仍必须按安全策略告警与升级主控
        self.fx.emit_run(
            "worker-x",
            ordinal=2,
            status="failed",
            origin="mcp",
            prompt_text="任务编号：T-261214-42 执行关键发布",
            error_failure={
                "class": "provider_error",
                "code": "OFAILED_PRECONDITION",
                "retryable": False,
                "message": "User location is not supported for the API use.",
            },
        )
        self.engine.poll_once()
        self.clock.advance(20)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.feishu_calls), 1)
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        self.assertEqual(self.notifier.webhook_calls[0]["action"], "deliver_brief")
        self.assertEqual(self.notifier.webhook_calls[0]["payload"]["trigger_reason"], "error_exhausted")

    def test_proactive_toggled_off_during_quiet_window_suppresses_flush(self) -> None:
        # 入桶时开启，90s 静默期内切换为 false -> 刷桶前复核拦截
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261214-51 回调模式：relay 请完成初稿",
            assistant_text="初稿完成",
        )
        self.engine.poll_once()
        self.assertIn("proj-cn", self.engine.state["project_buckets"])

        self.proactive_path.write_text(
            json.dumps({"version": 1, "projects": {str(self.proj_dir): {"proactive_enabled": False}}}),
            encoding="utf-8",
        )
        self.clock.advance(95)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)
        self.assertNotIn("proj-cn", self.engine.state["project_buckets"])

    # ---------------- T-261215-02 新增核心能力与防漏报回归套件 ----------------

    def _write_weekly_state(self, rate: float, week_id: Optional[str] = None, goals: Optional[List[Dict[str, Any]]] = None) -> Path:
        now_dt = dt.datetime.fromtimestamp(self.clock()).astimezone()
        iso_y, iso_w, _ = now_dt.date().isocalendar()
        wid = week_id if week_id is not None else f"{iso_y}-W{iso_w:02d}"
        ws_dir = self.proj_dir / "ops" / "ceo"
        ws_dir.mkdir(parents=True, exist_ok=True)
        ws_path = ws_dir / "weekly-state.json"
        objs = goals if goals is not None else [
            {"id": "O1", "title": "商业变现破零", "weight": 0.6, "completion_rate": rate},
            {"id": "O2", "title": "渠道流量增长", "weight": 0.4, "completion_rate": rate},
        ]
        doc = {
            "schema_version": "1.0",
            "project": "proj-cn",
            "goals_confirmed": True,
            "goal_status": "active",
            "week_id": wid,
            "objectives": objs,
            "summary": {
                "week_id": wid,
                "goals_ready": True,
                "goal_status": "active",
                "weighted_completion_rate": rate,
            },
        }
        ws_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return ws_path

    def test_waiting_for_input_and_runtime_request_penetrate_ceo_even_when_proactive_disabled(self) -> None:
        # 即使项目关闭主动推进，阻塞/等待输入也必须最高优穿透 CEO！
        self.proactive_path.write_text(
            json.dumps({"version": 1, "projects": {str(self.proj_dir): {"proactive_enabled": False}}}),
            encoding="utf-8",
        )

        # 场景 1: run.updated 携带 waitingForInput=True
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="running",
            origin="mcp",
            prompt_text="任务编号：T-261215-11 登录后台拉数",
            assistant_text="请扫描页面二维码完成登录确认。",
            waiting_for_input=True,
        )
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        wh1 = self.notifier.webhook_calls[0]
        self.assertEqual(wh1["action"], "deliver_brief")
        self.assertEqual(wh1["payload"]["trigger_reason"], "blocked_escalation")
        self.assertEqual(wh1["payload"]["blocked_source"], "waiting_for_input")
        self.assertEqual(wh1["payload"]["ceo_thread_id"], "ceo-cn")

        # 场景 2: 原生 orchestration_v2_projection_runtime_requests 出现 pending 凭据请求
        with contextlib.closing(sqlite3.connect(self.fx.db_path)) as conn, conn:
            conn.execute(
                """
                INSERT INTO orchestration_v2_projection_runtime_requests
                (runtime_request_id, thread_id, kind, status, created_at, resolved_at, payload_json)
                VALUES (?, ?, 'secret', 'pending', '2026-12-15T04:00:00Z', NULL, ?)
                """,
                ("rr-001", "worker-x", json.dumps({"title": "请输入 Stripe API Secret Key"}, ensure_ascii=False)),
            )
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 2)
        wh2 = self.notifier.webhook_calls[1]
        self.assertEqual(wh2["payload"]["trigger_reason"], "blocked_escalation")
        self.assertIn("Stripe API Secret Key", wh2["payload"]["brief_markdown"])
        # 幂等去重：再次扫描不重复发送
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 2)

    def test_blocked_explicit_and_semantic_penetration_vs_normal_risk_tips_no_false_positive(self) -> None:
        # 1. 普通顺利完工 + 附带「风险提示」与「后续可选建议」+ 指标表：严禁误判阻塞！
        normal_with_risks = (
            "已完成任务 **T-261215-21** 全量部署与回归验收，所有检查全绿。\n\n"
            "| 维度 | 状态 | 说明 |\n"
            "| --- | --- | --- |\n"
            "| O1 | 0% | 当前唯一硬阻塞为主理人 2 分钟实名开关 |\n\n"
            "### 风险提示\n"
            "- 如果后续需要切换海外新区域，需要提供对应 API Token 并确认代理节点。\n\n"
            "### 后续可选建议\n"
            "- 建议本周五前请老板拍板是否追加方向 B 投放预算。\n"
        )
        self.assertIsNone(detect_blocked_reply(normal_with_risks))

        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-21 完成常规发布",
            assistant_text=normal_with_risks,
        )
        self.engine.poll_once()
        self.clock.advance(120)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

        # 2. 显式阻塞标识【阻塞上报｜需主控介入】立即穿透唤醒 CEO（绕过 90s 静默窗）
        self.fx.emit_run(
            "worker-ze",
            ordinal=2,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-22 绑定收款账号",
            assistant_text="【阻塞上报｜需主控介入】\n当前停在 Stripe KYC 实名步骤，需老板扫码完成人脸验证后才能继续。",
        )
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        self.assertEqual(self.notifier.webhook_calls[0]["payload"]["trigger_reason"], "blocked_escalation")
        self.assertEqual(self.notifier.webhook_calls[0]["payload"]["blocked_source"], "explicit_marker")

        # 3. 无显式标记，但高置信语义阻塞（遇 CAPTCHA / 短信验证码 / 强制要求 +86 手机号接码）：秒级穿透！
        self.fx.emit_run(
            "worker-x",
            ordinal=3,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-23 注册联盟后台",
            assistant_text="已定位官方注册入口，但卡在人机验证 CAPTCHA 与短信验证码步骤，无法自动绕过，请老板协助接码后才能继续。",
        )
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 2)
        self.assertEqual(self.notifier.webhook_calls[1]["payload"]["trigger_reason"], "blocked_escalation")
        self.assertEqual(self.notifier.webhook_calls[1]["payload"]["blocked_source"], "semantic_blocked")

    def test_blocked_dedupes_when_subagent_already_reported_to_ceo(self) -> None:
        # 模拟子容器已主动向 ceo-cn 发过阻塞上报消息 -> watchdog 检测到后去重不再二次推送
        with contextlib.closing(sqlite3.connect(self.fx.db_path)) as conn, conn:
            conn.execute(
                "INSERT INTO orchestration_v2_projection_messages VALUES (?, ?, 'user', ?)",
                (
                    "message:mcp:worker-ze:blocked-report-1",
                    "ceo-cn",
                    json.dumps(
                        {
                            "createdBy": "agent",
                            "createdAt": "2026-12-14T05:45:40Z",
                            "text": "【阻塞上报｜需主控介入】来源 worker-ze：需老板扫码确认。",
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-24 执行注册",
            assistant_text="[BLOCKED_NEED_CEO]\n已主动向主控发送阻塞上报，等待扫码。",
        )
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

    def test_goal_driven_propulsion_fires_when_all_four_conditions_met_and_respects_all_guards(self) -> None:
        # 准备本周未达标目标（30.0%）
        self._write_weekly_state(rate=30.0)

        # 护栏 1：若同项目仍有其他 running 执行容器 -> 不触发自推进
        self.fx.emit_run("worker-x", ordinal=1, status="running", origin="mcp", prompt_text="并行跑数中")
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-31 第一棒单棒任务",
            assistant_text="已完成第一棒落地：https://my.feishu.cn/docx/Prop01",
            completed_at="2026-12-14T06:00:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

        # 条件全满足：worker-x 也完工，前线彻底空闲 + proactive_enabled=true + 周目标 30% < 100% -> 触发 goal_propulsion!
        self.fx.emit_run(
            "worker-x",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-32 收尾任务",
            assistant_text="并行跑数已收口：https://my.feishu.cn/docx/Prop02",
            completed_at="2026-12-14T06:02:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        wh1 = self.notifier.webhook_calls[0]
        self.assertEqual(wh1["action"], "deliver_brief")
        self.assertEqual(wh1["payload"]["trigger_reason"], "goal_propulsion")
        self.assertEqual(wh1["payload"]["propulsion_mode"], "auto_continue")
        self.assertIn("30.0%", wh1["payload"]["brief_markdown"])

        # 护栏 2：15 分钟冷却期内再完工 -> 严禁重复推进
        self.fx.emit_run(
            "worker-ze",
            ordinal=2,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-33 冷却期内完工",
            assistant_text="冷却期内产出：https://my.feishu.cn/docx/Prop03",
            completed_at="2026-12-14T06:06:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(120)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)

        # 护栏 3：连续 2 次推进无进度且无新交付链接 -> 第 2 次触发熔断换打法升级（stagnation_pivot），此后彻底暂停原地推进！
        self.clock.advance(950)  # 过 15m 冷却
        self.fx.emit_run(
            "worker-ze",
            ordinal=3,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-34 巡检无增量 1",
            assistant_text="复核完毕，当前指标仍维持 30.0%，暂无新链接。",
            completed_at="2026-12-14T06:25:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        # no_progress_streak=1 (<2)，允许第 2 次推进
        self.assertEqual(len(self.notifier.webhook_calls), 2)
        self.assertEqual(self.notifier.webhook_calls[1]["payload"]["propulsion_mode"], "auto_continue")

        self.clock.advance(950)  # 再过 15m 冷却
        self.fx.emit_run(
            "worker-ze",
            ordinal=4,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-35 巡检无增量 2",
            assistant_text="再次核查完毕，指标仍维持 30.0%，无新增产物。",
            completed_at="2026-12-14T06:45:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        # no_progress_streak=2 -> 触发 stagnation_pivot 熔断升级！
        self.assertEqual(len(self.notifier.webhook_calls), 3)
        self.assertEqual(self.notifier.webhook_calls[2]["payload"]["propulsion_mode"], "stagnation_pivot")
        self.assertIn("无进展熔断升级", self.notifier.webhook_calls[2]["payload"]["brief_markdown"])

        # 熔断生效后即使再过 20 分钟也不再推进
        self.clock.advance(1200)
        self.fx.emit_run(
            "worker-ze",
            ordinal=5,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-36 熔断期内完工",
            assistant_text="仍有零星操作完成。",
            completed_at="2026-12-14T07:10:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 3)

    def test_goal_propulsion_blocked_when_proactive_disabled_or_goal_100pct_or_stale_week(self) -> None:
        # 1. proactive_enabled=false -> 不触发
        self._write_weekly_state(rate=40.0)
        self.proactive_path.write_text(
            json.dumps({"version": 1, "projects": {str(self.proj_dir): {"proactive_enabled": False}}}),
            encoding="utf-8",
        )
        self.fx.emit_run("worker-ze", ordinal=1, status="completed", origin="mcp", assistant_text="单棒完工 A")
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

        # 2. 重新开启但本周目标已达 100% -> 不触发
        self.proactive_path.write_text(
            json.dumps({"version": 1, "projects": {str(self.proj_dir): {"proactive_enabled": True}}}),
            encoding="utf-8",
        )
        self._write_weekly_state(rate=100.0)
        self.fx.emit_run("worker-ze", ordinal=2, status="completed", origin="mcp", assistant_text="单棒完工 B")
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

        # 3. 过期旧周账本（如 2025-W01）-> 不触发
        self._write_weekly_state(rate=20.0, week_id="2025-W01")
        self.assertFalse(inspect_weekly_goal_state(str(self.proj_dir), self.clock())["eligible"])
        self.fx.emit_run("worker-ze", ordinal=3, status="completed", origin="mcp", assistant_text="单棒完工 C")
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

    def test_exact_relay_line_matching_rejects_inline_spec_examples(self) -> None:
        # 必须拒绝正文示例/括号举例/代码块/否定句中的 relay 字样（回归修复 T-261214-08 真实误报）
        spec_prompt = (
            "请在仓库落地静默过滤闸：\n"
            "- 执行线程对应派发消息中显式包含接力标记（如 [接力回执：relay] 或 回调模式：relay）的任务完工需交棒；\n"
            "- 严禁在普通单棒写 [接力回执：relay]；\n"
            "```\n"
            "[接力回执：relay]\n"
            "```\n"
            "无需回投主控。"
        )
        self.assertFalse(has_explicit_relay_marker(spec_prompt))
        # 独立指令行与规范任务头仍精确命中
        self.assertTrue(has_explicit_relay_marker("任务编号：T-261215-05\n[接力回执：relay]\n请完成第一棒"))
        self.assertTrue(has_explicit_relay_marker("- **回调模式**：`relay`"))
        self.assertTrue(has_explicit_relay_marker("任务编号：T-261215-06 [接力回执：relay] 执行接力"))

    def test_network_error_retryable_false_auto_heals_and_post_sleep_offline_grace_recovers(self) -> None:
        # 回归修复 15:20 ordinal:10 漏报：transport_error + NETWORK_ERROR + retryable=False 必须判为 transient 并自动续跑！
        cls = classify_error_item(
            "failed",
            {
                "title": "Provider error",
                "status": "failed",
                "failure": {
                    "class": "transport_error",
                    "code": "NETWORK_ERROR",
                    "retryable": False,
                    "message": "There was a network issue connecting to Antigravity. Retry this turn.",
                },
            },
        )
        self.assertEqual(cls["category"], "transient")

        # 模拟离线/休眠导致首次投递失败，且时钟直接跳变 90 分钟超过 ttl -> 唤醒后必须给 1 次宽限重投而不是直接丢弃！
        fail_first = {"should_fail": True}
        orig_post = self.notifier.post_webhook

        def flaky_post(action: str, batch_id: str, coalesce_key: str, payload_obj: Dict[str, Any]) -> Tuple[bool, str]:
            if fail_first["should_fail"]:
                return False, "network_error:ssl_eof"
            return orig_post(action, batch_id, coalesce_key, payload_obj)

        self.notifier.post_webhook = flaky_post  # type: ignore[assignment]
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="failed",
            origin="mcp",
            error_failure={
                "class": "transport_error",
                "code": "NETWORK_ERROR",
                "retryable": False,
                "message": "There was a network issue connecting to Antigravity. Retry this turn.",
            },
        )
        self.engine.poll_once()
        self.clock.advance(21)
        self.engine.poll_once()
        # 首次离线失败进入 webhook_retry_queue
        self.assertEqual(len(self.notifier.webhook_calls), 0)
        self.assertEqual(len(self.engine.state["webhook_retry_queue"]), 1)

        # 模拟笔记本休眠 90 分钟（> 60m TTL）后唤醒且网络恢复
        fail_first["should_fail"] = False
        self.clock.advance(5400)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        self.assertEqual(self.notifier.webhook_calls[0]["action"], "auto_retry")
        self.assertEqual(len(self.engine.state["webhook_retry_queue"]), 0)

    def test_deliverables_atomic_write_dedupe_and_cap_five(self) -> None:
        # 连续产生 7 条不同交付 + 重复 task_id 刷新 + 主控自身完结（应排除）
        for i in range(1, 8):
            self.fx.emit_run(
                "worker-ze",
                ordinal=i,
                status="completed",
                origin="mcp",
                prompt_text=f"任务编号：T-261214-6{i} 执行交付 {i}",
                assistant_text=f"第 {i} 项交付物已发布：https://my.feishu.cn/docx/Doc00{i}",
                completed_at=f"2026-12-14T12:0{i}:00Z",
            )
            self.engine.poll_once()

        # 同线程同 task_id (T-261214-67) 补充更新 -> 应去重保留最新摘要，不占两条槽位
        self.fx.emit_run(
            "worker-ze",
            ordinal=8,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261214-67 补充修订",
            assistant_text="第 7 项交付物修订终版已发布：https://my.feishu.cn/docx/Doc007Final",
            completed_at="2026-12-14T12:09:00Z",
        )
        # 主控线程自身完结 -> 绝不写入 recent-deliverables.json
        self.fx.emit_run(
            "ceo-cn",
            ordinal=1,
            status="completed",
            origin="user",
            prompt_text="查看进度",
            assistant_text="已派发任务 T-261214-67",
            completed_at="2026-12-14T12:10:00Z",
        )
        self.engine.poll_once()

        doc = json.loads(self.deliverables_path.read_text(encoding="utf-8"))
        canon_key = canonical_project_root(str(self.proj_dir))
        items = doc["projects"][canon_key]
        self.assertEqual(len(items), 5)
        self.assertEqual([it["task_id"] for it in items], ["T-261214-67", "T-261214-66", "T-261214-65", "T-261214-64", "T-261214-63"])
        self.assertIn("修订终版", items[0]["summary"])
        self.assertEqual(items[0]["links"][0]["url"], "https://my.feishu.cn/docx/Doc007Final")
        # 确认无残留原子写入临时文件
        leftovers = list(self.deliverables_path.parent.glob(f".{self.deliverables_path.name}.tmp.*"))
        self.assertEqual(leftovers, [])

    def test_relay_marker_and_link_extractor_helpers(self) -> None:
        self.assertTrue(has_explicit_relay_marker("任务编号：T-261214-01\n[接力回执：relay]"))
        self.assertTrue(has_explicit_relay_marker("- **回调模式**：`relay`"))
        self.assertTrue(has_explicit_relay_marker("回调模式: RELAY"))
        self.assertFalse(has_explicit_relay_marker("回调模式：terminal"))
        self.assertFalse(has_explicit_relay_marker("请重启 relay 代理服务"))
        self.assertFalse(has_explicit_relay_marker("任务编号：T-261214-01 默认单棒完工"))

        long_summary = extract_deliverable_summary("这是一段非常长的交付摘要" * 20, max_chars=140)
        self.assertLessEqual(len(long_summary), 140)
        links = extract_deliverable_links("见 https://my.feishu.cn/sheets/Sheet1 与 https://github.com/a/b/issues/9")
        self.assertEqual(links[0]["label"], "飞书表格")
        self.assertEqual(links[1]["label"], "Issue #9 (b)")

    def test_fresh_terminal_prompt_after_failed_relay_does_not_falsely_inherit_relay(self) -> None:
        # 1. 旧轮次为 relay 且失败进入待重试队列
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="failed",
            origin="mcp",
            prompt_text="任务编号：T-261214-71 [接力回执：relay] 第一棒",
            error_failure={"class": "transport_error", "code": "STREAM_IDLE_TIMEOUT", "retryable": True, "message": "timed out"},
        )
        self.engine.poll_once()
        # 2. 冷却未到前，主控直接派发了一个全新的普通单棒任务（不含 relay，非 watchdog 自动续跑）
        self.fx.emit_run(
            "worker-ze",
            ordinal=2,
            status="running",
            origin="mcp",
            prompt_text="请只更新一下文档标题",
        )
        self.engine.poll_once()
        self.fx.emit_run(
            "worker-ze",
            ordinal=2,
            status="completed",
            origin="mcp",
            prompt_text="请只更新一下文档标题",
            assistant_text="文档标题已更新完成。",
            completed_at="2026-12-14T13:00:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(120)
        self.engine.poll_once()
        # 绝不能误继承旧失败轮次的 relay 标记去唤醒主控
        self.assertEqual(len(self.notifier.webhook_calls), 0)

    def test_backfill_recent_deliverables_populates_and_excludes_ceo(self) -> None:
        self.fx.emit_run(
            "worker-x",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261214-81 发布演示页",
            assistant_text="演示页已发布：[Matrix Demo](https://spacebit.cn/matrix-demo/v2/)",
            completed_at="2026-12-14T14:00:00Z",
        )
        self.fx.emit_run(
            "ceo-cn",
            ordinal=1,
            status="completed",
            origin="user",
            prompt_text="汇报状态",
            assistant_text="大衍回复不应落盘",
            completed_at="2026-12-14T14:05:00Z",
        )
        # 不运行 poll_once，直接调用 backfill_recent_deliverables
        res = self.engine.backfill_recent_deliverables()
        self.assertEqual(res["projects"], 1)
        self.assertEqual(res["items"], 1)
        doc = json.loads(self.deliverables_path.read_text(encoding="utf-8"))
        items = doc["projects"][canonical_project_root(str(self.proj_dir))]
        self.assertEqual(items[0]["thread_id"], "worker-x")
        self.assertEqual(items[0]["task_id"], "T-261214-81")
        self.assertEqual(items[0]["links"][0]["url"], "https://spacebit.cn/matrix-demo/v2/")

    def test_legacy_non_relay_bucket_in_state_is_silenced_on_flush(self) -> None:
        now = self.clock()
        self.engine.state["project_buckets"]["proj-cn"] = {
            "project_id": "proj-cn",
            "project_title": "Claude视频中国风",
            "ceo_thread_id": "ceo-cn",
            "ceo_title": "⭐ Claude视频中国风｜大衍",
            "first_at": now - 100,
            "last_at": now - 100,
            "next_check_at": now - 10,
            "urgent": False,
            "items": [{"thread_id": "worker-ze", "thread_title": "专线 · 泽", "digest": "旧版单棒"}],
            "failures": [],
        }
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)
        self.assertNotIn("proj-cn", self.engine.state["project_buckets"])

    # ---------------- T-261215-02 新增核心能力与防漏报回归套件 ----------------

    def _write_weekly_state(self, rate: float, week_id: Optional[str] = None, goals: Optional[List[Dict[str, Any]]] = None) -> Path:
        now_dt = dt.datetime.fromtimestamp(self.clock()).astimezone()
        iso_y, iso_w, _ = now_dt.date().isocalendar()
        wid = week_id if week_id is not None else f"{iso_y}-W{iso_w:02d}"
        ws_dir = self.proj_dir / "ops" / "ceo"
        ws_dir.mkdir(parents=True, exist_ok=True)
        ws_path = ws_dir / "weekly-state.json"
        objs = goals if goals is not None else [
            {"id": "O1", "title": "商业变现破零", "weight": 0.6, "completion_rate": rate},
            {"id": "O2", "title": "渠道流量增长", "weight": 0.4, "completion_rate": rate},
        ]
        doc = {
            "schema_version": "1.0",
            "project": "proj-cn",
            "goals_confirmed": True,
            "goal_status": "active",
            "week_id": wid,
            "objectives": objs,
            "summary": {
                "week_id": wid,
                "goals_ready": True,
                "goal_status": "active",
                "weighted_completion_rate": rate,
            },
        }
        ws_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return ws_path

    def test_waiting_for_input_and_runtime_request_penetrate_ceo_even_when_proactive_disabled(self) -> None:
        # 即使项目关闭主动推进，阻塞/等待输入也必须最高优穿透 CEO！
        self.proactive_path.write_text(
            json.dumps({"version": 1, "projects": {str(self.proj_dir): {"proactive_enabled": False}}}),
            encoding="utf-8",
        )

        # 场景 1: run.updated 携带 waitingForInput=True
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="running",
            origin="mcp",
            prompt_text="任务编号：T-261215-11 登录后台拉数",
            assistant_text="请扫描页面二维码完成登录确认。",
            waiting_for_input=True,
        )
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        wh1 = self.notifier.webhook_calls[0]
        self.assertEqual(wh1["action"], "deliver_brief")
        self.assertEqual(wh1["payload"]["trigger_reason"], "blocked_escalation")
        self.assertEqual(wh1["payload"]["blocked_source"], "waiting_for_input")
        self.assertEqual(wh1["payload"]["ceo_thread_id"], "ceo-cn")

        # 场景 2: 原生 orchestration_v2_projection_runtime_requests 出现 pending 凭据请求
        with contextlib.closing(sqlite3.connect(self.fx.db_path)) as conn, conn:
            conn.execute(
                """
                INSERT INTO orchestration_v2_projection_runtime_requests
                (runtime_request_id, thread_id, kind, status, created_at, resolved_at, payload_json)
                VALUES (?, ?, 'secret', 'pending', '2026-12-15T04:00:00Z', NULL, ?)
                """,
                ("rr-001", "worker-x", json.dumps({"title": "请输入 Stripe API Secret Key"}, ensure_ascii=False)),
            )
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 2)
        wh2 = self.notifier.webhook_calls[1]
        self.assertEqual(wh2["payload"]["trigger_reason"], "blocked_escalation")
        self.assertIn("Stripe API Secret Key", wh2["payload"]["brief_markdown"])
        # 幂等去重：再次扫描不重复发送
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 2)

    def test_blocked_explicit_and_semantic_penetration_vs_normal_risk_tips_no_false_positive(self) -> None:
        # 1. 普通顺利完工 + 附带「风险提示」与「后续可选建议」+ 指标表：严禁误判阻塞！
        normal_with_risks = (
            "已完成任务 **T-261215-21** 全量部署与回归验收，所有检查全绿。\n\n"
            "| 维度 | 状态 | 说明 |\n"
            "| --- | --- | --- |\n"
            "| O1 | 0% | 当前唯一硬阻塞为主理人 2 分钟实名开关 |\n\n"
            "### 风险提示\n"
            "- 如果后续需要切换海外新区域，需要提供对应 API Token 并确认代理节点。\n\n"
            "### 后续可选建议\n"
            "- 建议本周五前请老板拍板是否追加方向 B 投放预算。\n"
        )
        self.assertIsNone(detect_blocked_reply(normal_with_risks))

        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-21 完成常规发布",
            assistant_text=normal_with_risks,
        )
        self.engine.poll_once()
        self.clock.advance(120)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

        # 2. 显式阻塞标识【阻塞上报｜需主控介入】立即穿透唤醒 CEO（绕过 90s 静默窗）
        self.fx.emit_run(
            "worker-ze",
            ordinal=2,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-22 绑定收款账号",
            assistant_text="【阻塞上报｜需主控介入】\n当前停在 Stripe KYC 实名步骤，需老板扫码完成人脸验证后才能继续。",
        )
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        self.assertEqual(self.notifier.webhook_calls[0]["payload"]["trigger_reason"], "blocked_escalation")
        self.assertEqual(self.notifier.webhook_calls[0]["payload"]["blocked_source"], "explicit_marker")

        # 3. 无显式标记，但高置信语义阻塞（遇 CAPTCHA / 短信验证码 / 强制要求 +86 手机号接码）：秒级穿透！
        self.fx.emit_run(
            "worker-x",
            ordinal=3,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-23 注册联盟后台",
            assistant_text="已定位官方注册入口，但卡在人机验证 CAPTCHA 与短信验证码步骤，无法自动绕过，请老板协助接码后才能继续。",
        )
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 2)
        self.assertEqual(self.notifier.webhook_calls[1]["payload"]["trigger_reason"], "blocked_escalation")
        self.assertEqual(self.notifier.webhook_calls[1]["payload"]["blocked_source"], "semantic_blocked")

    def test_blocked_dedupes_when_subagent_already_reported_to_ceo(self) -> None:
        # 模拟子容器已主动向 ceo-cn 发过阻塞上报消息 -> watchdog 检测到后去重不再二次推送
        with contextlib.closing(sqlite3.connect(self.fx.db_path)) as conn, conn:
            conn.execute(
                "INSERT INTO orchestration_v2_projection_messages VALUES (?, ?, 'user', ?)",
                (
                    "message:mcp:worker-ze:blocked-report-1",
                    "ceo-cn",
                    json.dumps(
                        {
                            "createdBy": "agent",
                            "createdAt": "2026-12-14T05:45:40Z",
                            "text": "【阻塞上报｜需主控介入】来源 worker-ze：需老板扫码确认。",
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-24 执行注册",
            assistant_text="[BLOCKED_NEED_CEO]\n已主动向主控发送阻塞上报，等待扫码。",
        )
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

    def test_goal_driven_propulsion_fires_when_all_four_conditions_met_and_respects_all_guards(self) -> None:
        # 准备本周未达标目标（30.0%）
        self._write_weekly_state(rate=30.0)

        # 护栏 1：若同项目仍有其他 running 执行容器 -> 不触发自推进
        self.fx.emit_run("worker-x", ordinal=1, status="running", origin="mcp", prompt_text="并行跑数中")
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-31 第一棒单棒任务",
            assistant_text="已完成第一棒落地：https://my.feishu.cn/docx/Prop01",
            completed_at="2026-12-14T06:00:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

        # 条件全满足：worker-x 也完工，前线彻底空闲 + proactive_enabled=true + 周目标 30% < 100% -> 触发 goal_propulsion!
        self.fx.emit_run(
            "worker-x",
            ordinal=1,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-32 收尾任务",
            assistant_text="并行跑数已收口：https://my.feishu.cn/docx/Prop02",
            completed_at="2026-12-14T06:02:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        wh1 = self.notifier.webhook_calls[0]
        self.assertEqual(wh1["action"], "deliver_brief")
        self.assertEqual(wh1["payload"]["trigger_reason"], "goal_propulsion")
        self.assertEqual(wh1["payload"]["propulsion_mode"], "auto_continue")
        self.assertIn("30.0%", wh1["payload"]["brief_markdown"])

        # 护栏 2：15 分钟冷却期内再完工 -> 严禁重复推进
        self.fx.emit_run(
            "worker-ze",
            ordinal=2,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-33 冷却期内完工",
            assistant_text="冷却期内产出：https://my.feishu.cn/docx/Prop03",
            completed_at="2026-12-14T06:06:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(120)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)

        # 护栏 3：连续 2 次推进无进度且无新交付链接 -> 第 2 次触发熔断换打法升级（stagnation_pivot），此后彻底暂停原地推进！
        self.clock.advance(950)  # 过 15m 冷却
        self.fx.emit_run(
            "worker-ze",
            ordinal=3,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-34 巡检无增量 1",
            assistant_text="复核完毕，当前指标仍维持 30.0%，暂无新链接。",
            completed_at="2026-12-14T06:25:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        # no_progress_streak=1 (<2)，允许第 2 次推进
        self.assertEqual(len(self.notifier.webhook_calls), 2)
        self.assertEqual(self.notifier.webhook_calls[1]["payload"]["propulsion_mode"], "auto_continue")

        self.clock.advance(950)  # 再过 15m 冷却
        self.fx.emit_run(
            "worker-ze",
            ordinal=4,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-35 巡检无增量 2",
            assistant_text="再次核查完毕，指标仍维持 30.0%，无新增产物。",
            completed_at="2026-12-14T06:45:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        # no_progress_streak=2 -> 触发 stagnation_pivot 熔断升级！
        self.assertEqual(len(self.notifier.webhook_calls), 3)
        self.assertEqual(self.notifier.webhook_calls[2]["payload"]["propulsion_mode"], "stagnation_pivot")
        self.assertIn("无进展熔断升级", self.notifier.webhook_calls[2]["payload"]["brief_markdown"])

        # 熔断生效后即使再过 20 分钟也不再推进
        self.clock.advance(1200)
        self.fx.emit_run(
            "worker-ze",
            ordinal=5,
            status="completed",
            origin="mcp",
            prompt_text="任务编号：T-261215-36 熔断期内完工",
            assistant_text="仍有零星操作完成。",
            completed_at="2026-12-14T07:10:00Z",
        )
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 3)

    def test_goal_propulsion_blocked_when_proactive_disabled_or_goal_100pct_or_stale_week(self) -> None:
        # 1. proactive_enabled=false -> 不触发
        self._write_weekly_state(rate=40.0)
        self.proactive_path.write_text(
            json.dumps({"version": 1, "projects": {str(self.proj_dir): {"proactive_enabled": False}}}),
            encoding="utf-8",
        )
        self.fx.emit_run("worker-ze", ordinal=1, status="completed", origin="mcp", assistant_text="单棒完工 A")
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

        # 2. 重新开启但本周目标已达 100% -> 不触发
        self.proactive_path.write_text(
            json.dumps({"version": 1, "projects": {str(self.proj_dir): {"proactive_enabled": True}}}),
            encoding="utf-8",
        )
        self._write_weekly_state(rate=100.0)
        self.fx.emit_run("worker-ze", ordinal=2, status="completed", origin="mcp", assistant_text="单棒完工 B")
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

        # 3. 过期旧周账本（如 2025-W01）-> 不触发
        self._write_weekly_state(rate=20.0, week_id="2025-W01")
        self.assertFalse(inspect_weekly_goal_state(str(self.proj_dir), self.clock())["eligible"])
        self.fx.emit_run("worker-ze", ordinal=3, status="completed", origin="mcp", assistant_text="单棒完工 C")
        self.engine.poll_once()
        self.clock.advance(35)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

    def test_exact_relay_line_matching_rejects_inline_spec_examples(self) -> None:
        # 必须拒绝正文示例/括号举例/代码块/否定句中的 relay 字样（回归修复 T-261214-08 真实误报）
        spec_prompt = (
            "请在仓库落地静默过滤闸：\n"
            "- 执行线程对应派发消息中显式包含接力标记（如 [接力回执：relay] 或 回调模式：relay）的任务完工需交棒；\n"
            "- 严禁在普通单棒写 [接力回执：relay]；\n"
            "```\n"
            "[接力回执：relay]\n"
            "```\n"
            "无需回投主控。"
        )
        self.assertFalse(has_explicit_relay_marker(spec_prompt))
        # 独立指令行与规范任务头仍精确命中
        self.assertTrue(has_explicit_relay_marker("任务编号：T-261215-05\n[接力回执：relay]\n请完成第一棒"))
        self.assertTrue(has_explicit_relay_marker("- **回调模式**：`relay`"))
        self.assertTrue(has_explicit_relay_marker("任务编号：T-261215-06 [接力回执：relay] 执行接力"))

    def test_network_error_retryable_false_auto_heals_and_post_sleep_offline_grace_recovers(self) -> None:
        # 回归修复 15:20 ordinal:10 漏报：transport_error + NETWORK_ERROR + retryable=False 必须判为 transient 并自动续跑！
        cls = classify_error_item(
            "failed",
            {
                "title": "Provider error",
                "status": "failed",
                "failure": {
                    "class": "transport_error",
                    "code": "NETWORK_ERROR",
                    "retryable": False,
                    "message": "There was a network issue connecting to Antigravity. Retry this turn.",
                },
            },
        )
        self.assertEqual(cls["category"], "transient")

        # 模拟离线/休眠导致首次投递失败，且时钟直接跳变 90 分钟超过 ttl -> 唤醒后必须给 1 次宽限重投而不是直接丢弃！
        fail_first = {"should_fail": True}
        orig_post = self.notifier.post_webhook

        def flaky_post(action: str, batch_id: str, coalesce_key: str, payload_obj: Dict[str, Any]) -> Tuple[bool, str]:
            if fail_first["should_fail"]:
                return False, "network_error:ssl_eof"
            return orig_post(action, batch_id, coalesce_key, payload_obj)

        self.notifier.post_webhook = flaky_post  # type: ignore[assignment]
        self.fx.emit_run(
            "worker-ze",
            ordinal=1,
            status="failed",
            origin="mcp",
            error_failure={
                "class": "transport_error",
                "code": "NETWORK_ERROR",
                "retryable": False,
                "message": "There was a network issue connecting to Antigravity. Retry this turn.",
            },
        )
        self.engine.poll_once()
        self.clock.advance(21)
        self.engine.poll_once()
        # 首次离线失败进入 webhook_retry_queue
        self.assertEqual(len(self.notifier.webhook_calls), 0)
        self.assertEqual(len(self.engine.state["webhook_retry_queue"]), 1)

        # 模拟笔记本休眠 90 分钟（> 60m TTL）后唤醒且网络恢复
        fail_first["should_fail"] = False
        self.clock.advance(5400)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
        self.assertEqual(self.notifier.webhook_calls[0]["action"], "auto_retry")
        self.assertEqual(len(self.engine.state["webhook_retry_queue"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
