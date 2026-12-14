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
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from t3_watchdog import Notifier, T3WatchdogEngine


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
        comp_at = "2026-12-14T05:45:50Z" if status != "running" else None
        run_payload = {
            "id": run_id,
            "threadId": tid,
            "ordinal": ordinal,
            "status": status,
            "userMessageId": umid,
            "requestedAt": req_at,
            "startedAt": req_at,
            "completedAt": comp_at,
        }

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

            ev_type = "run.created" if status == "running" else "run.updated"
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
        self.fx = WatchdogTestFixture(Path(self.tmp.name))
        self.clock = FakeClock()
        self.fx.add_project("proj-cn", "Claude视频中国风", "/tmp/cn")
        self.fx.add_thread("ceo-cn", "proj-cn", "⭐ Claude视频中国风｜大衍")
        self.fx.add_thread("worker-ze", "proj-cn", "专线 · 泽（中国风 · 历史人文）")
        self.fx.add_thread("worker-x", "proj-cn", "专线 · X 实操长文")
        self.fx.add_thread("thread:hub:01", "proj-cn", "🏛️ 全局异常与回执收发秘书")

        self.cfg = {
            "t3_userdata_dir": str(self.fx.userdata),
            "runtime_dir": str(self.fx.runtime),
            "t3_registry_path": str(Path(self.tmp.name) / "nonexistent-reg.json"),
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
        # 1. 专线·泽发生 STREAM_IDLE_TIMEOUT (瞬态可重试)
        run6 = self.fx.emit_run(
            "worker-ze",
            ordinal=6,
            status="failed",
            origin="mcp",
            prompt_text="任务编号：T-261214-01 请制作圣约翰成片",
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

        # 3. 续跑轮次 ordinal 7（由秘书线程派发固定续跑语，不含原任务号）成功完结，且穿透后台子任务唤醒 ordinal 8
        self.fx.emit_run("worker-ze", ordinal=7, status="completed", origin="mcp", prompt_text="上一轮因上游连接超时或瞬态断流中断", assistant_text="阶段一完成")
        self.fx.emit_run(
            "worker-ze",
            ordinal=8,
            status="completed",
            origin="bg",
            assistant_text="圣约翰旧址成片与字幕校验已全部收口交付。",
        )
        self.engine.poll_once()
        # 静默未满 90s 前暂不发主控简报
        self.assertEqual(len(self.notifier.webhook_calls), 1)

        # 4. 推进 91s All-Settled 栅栏放行 -> 打包呈报 1 条收口简报给 CEO，且附带自愈记录
        self.clock.advance(91)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 2)
        wh2 = self.notifier.webhook_calls[1]
        self.assertEqual(wh2["action"], "deliver_brief")
        self.assertEqual(wh2["payload"]["ceo_thread_id"], "ceo-cn")
        brief = wh2["payload"]["brief_markdown"]
        self.assertIn("T-261214-01", brief)
        self.assertIn("STREAM_IDLE_TIMEOUT", brief)
        self.assertIn("自动唤醒续跑自愈 1 次", brief)
        self.assertIn("圣约翰旧址成片与字幕校验已全部收口交付", brief)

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

        # 两条 MCP 专线并行：泽先完结，X 仍在 running -> 满 95s 也不提前打扰主控（等 All-Settled）
        self.fx.emit_run("worker-x", ordinal=2, status="running", origin="mcp")
        self.fx.emit_run("worker-ze", ordinal=2, status="completed", origin="mcp", assistant_text="专线泽初稿完成")
        self.engine.poll_once()
        self.clock.advance(95)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 0)

        # X 也完结 -> 再静默 91s 后合并 2 条成果一次性呈报 CEO！
        self.fx.emit_run("worker-x", ordinal=2, status="completed", origin="mcp", assistant_text="专线X长文完成")
        self.engine.poll_once()
        self.clock.advance(91)
        self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 1)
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

        # 连续 3 棒自动唤醒 CEO 正常放行，第 4 棒触发无人值守防自嗨上限被拦截，主人发言后恢复
        for step in range(1, 5):
            self.fx.emit_run("worker-ze", ordinal=step + 1, status="completed", origin="mcp", assistant_text=f"第{step}棒成果")
            self.engine.poll_once()
            self.clock.advance(95)
            self.engine.poll_once()
        self.assertEqual(len(self.notifier.webhook_calls), 3)

        # 主人在该项目发了一条消息 -> 重置连续自动接力计数
        self.fx.emit_run("ceo-cn", ordinal=10, status="running", origin="user", prompt_text="继续推进下一阶段")
        self.fx.emit_run("ceo-cn", ordinal=10, status="completed", origin="user", assistant_text="好的")
        self.fx.emit_run("worker-ze", ordinal=10, status="completed", origin="mcp", assistant_text="重置后新一棒成果")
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
