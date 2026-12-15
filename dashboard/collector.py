#!/usr/bin/env python3
"""Read-only multi-project weekly goal aggregator & proactive-control store.

Strictly read-only with respect to all external business repositories (`ops/ceo/*`).
Directly imports and reuses `dsh/scripts/ceo_progress_calc.py` for completion-rate,
goal-readiness, stagnation-breaker, and adaptive-cadence calculations.

Proactive toggle state is persisted atomically to the shared control file:
`~/.t3/project-proactive-controls.json` (overridable via `MAIN_CONTROL_PROACTIVE_CONFIG`).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlparse


REPO_ROOT = Path(__file__).resolve().parent.parent
CALC_SCRIPT_PATH = REPO_ROOT / "dsh" / "scripts" / "ceo_progress_calc.py"
DEFAULT_TZ = timezone(timedelta(hours=8))
MAX_DELIVERABLES_PER_PROJECT = 10

_CALC_MODULE: ModuleType | None = None
_CALC_LOCK = threading.Lock()
_PROACTIVE_WRITE_LOCK = threading.Lock()

GOAL_STATUS_SHORT_LABELS: dict[str, str] = {
    "active": "推进中",
    "missing_state_file": "缺少账本",
    "empty_goals": "目标为空",
    "stale_week": "滞后旧周",
    "unconfirmed_goals": "待确认",
    "invalid_json": "JSON 损坏",
    "invalid_state": "账本格式异常",
}

CADENCE_SHORT_LABELS: dict[str, str] = {
    "sprint": "Sprint 冲刺",
    "cruise": "Cruise 稳态",
    "autopilot": "Autopilot 巡航",
    "pending_goals": "待定目标",
    "paused": "已暂停",
}

SOURCE_LABELS: dict[str, str] = {
    "t3_registry": "T3 主控",
    "dsh_registry": "DSH 主控",
    "t3_project": "T3 项目",
    "local_scan": "本地发现",
}

MAIN_CONTROL_GENERATION_LABELS: dict[str, str] = {
    "v3": "🧠 大衍3",
    "legacy": "⭐ 旧版",
    "unknown": "未标注",
}

_GENERATION_PRIORITY: dict[str, int] = {
    "unknown": 0,
    "legacy": 1,
    "v3": 2,
}

_V3_MAIN_CONTROL_RE = re.compile(r"^\s*🧠\s+.+?[｜|]\s*大衍\s*3(?:\.0)?\s*$")
_LEGACY_MAIN_CONTROL_RE = re.compile(r"^\s*⭐\s+.+?[｜|]\s*(?:大衍|主控)\s*$")
_TRUTH_OUTCOME_HEADING_RE = re.compile(
    r"outcome|真实结果|真实业务结果|核心结果|业务结果|北极星|当前真相|实测结果|实测基线|达成结果|产出结果",
    re.IGNORECASE,
)
_TRUTH_BLOCKER_HEADING_RE = re.compile(
    r"卡点|阻塞|瓶颈|风险|待拍板|在跑|blocker",
    re.IGNORECASE,
)
_TRUTH_PITFALL_HEADING_RE = re.compile(
    r"雷区|否决|禁区|证伪|踩坑|教训|kill|pitfall|veto|dead[\s\-]?end|anti[\s\-]?pattern",
    re.IGNORECASE,
)
_TRUTH_UPDATED_RE = re.compile(
    r"(?:最后校准|更新时间|更新于|最后更新|updated[_\s-]*at|last\s+updated)\s*[：:]\s*([^｜|\n]+)",
    re.IGNORECASE,
)
_ORDERED_BULLET_RE = re.compile(r"^\d+[.)、]\s+")
_TABLE_SEP_RE = re.compile(r"^\|?[\s:\-|—]+\|?$")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")


class UnmanagedProjectError(ValueError):
    """Raised when attempting to toggle proactive control for an unknown project path."""


class InvalidProactivePayloadError(ValueError):
    """Raised when proactive update parameters fail validation."""


class ProactiveConfigError(RuntimeError):
    """Raised when the shared proactive controls file is corrupted during a write."""


@dataclass
class CollectorConfig:
    """Paths and discovery options for the dashboard collector."""

    t3_registry_path: Path | None = None
    dsh_registry_path: Path | None = None
    t3_db_path: Path | None = None
    proactive_config_path: Path | None = None
    deliverables_path: Path | None = None
    extra_scan_dirs: list[Path] | None = None

    @classmethod
    def from_env(
        cls,
        *,
        t3_registry_path: str | Path | None = None,
        dsh_registry_path: str | Path | None = None,
        t3_db_path: str | Path | None = None,
        proactive_config_path: str | Path | None = None,
        deliverables_path: str | Path | None = None,
        extra_scan_dirs: list[str | Path] | None = None,
    ) -> "CollectorConfig":
        home = Path.home()

        def _pick_path(
            explicit: str | Path | None, env_key: str, default: Path
        ) -> Path | None:
            if explicit is not None:
                text = str(explicit).strip()
                return Path(text).expanduser() if text else None
            env_val = os.environ.get(env_key)
            if env_val is not None:
                text = env_val.strip()
                return Path(text).expanduser() if text else None
            return default

        t3_reg = _pick_path(
            t3_registry_path,
            "GOALS_DASHBOARD_T3_REGISTRY",
            home / ".t3" / "project-main-controls.json",
        )
        dsh_reg = _pick_path(
            dsh_registry_path,
            "GOALS_DASHBOARD_DSH_REGISTRY",
            home / ".dsh" / "project-main-controls.json",
        )
        t3_db = _pick_path(
            t3_db_path,
            "GOALS_DASHBOARD_T3_DB",
            home / ".t3" / "userdata" / "statev2.sqlite",
        )
        proactive_cfg = _pick_path(
            proactive_config_path,
            "MAIN_CONTROL_PROACTIVE_CONFIG",
            home / ".t3" / "project-proactive-controls.json",
        )
        deliv_path = _pick_path(
            deliverables_path,
            "MAIN_CONTROL_DELIVERABLES_PATH",
            home / ".t3" / "recent-deliverables.json",
        )

        if extra_scan_dirs is not None:
            scan_dirs = [Path(p).expanduser() for p in extra_scan_dirs if str(p).strip()]
        else:
            env_scan = os.environ.get("GOALS_DASHBOARD_EXTRA_SCAN_DIRS")
            if env_scan is not None:
                scan_dirs = [
                    Path(p.strip()).expanduser()
                    for p in env_scan.split(":")
                    if p.strip()
                ]
            else:
                scan_dirs = [home / "Projects"]

        return cls(
            t3_registry_path=t3_reg,
            dsh_registry_path=dsh_reg,
            t3_db_path=t3_db,
            proactive_config_path=proactive_cfg,
            deliverables_path=deliv_path,
            extra_scan_dirs=scan_dirs,
        )


@dataclass
class DiscoveredProject:
    """Merged metadata for a single canonical project root."""

    root: str
    display_name: str
    sources: list[str] = field(default_factory=list)
    registry_updated_at: str | None = None
    main_thread_id: str | None = None
    main_session_id: str | None = None
    main_control_title: str | None = None
    main_control_generation: str = "unknown"
    _name_priority: int = 99


def classify_main_control_title(title: str | None) -> str:
    """Classify a main-control title into 'v3' (🧠 <proj>｜大衍3), 'legacy' (⭐ <proj>｜大衍/主控), or 'unknown'."""
    text = str(title or "").strip()
    if not text:
        return "unknown"
    if _V3_MAIN_CONTROL_RE.match(text):
        return "v3"
    if _LEGACY_MAIN_CONTROL_RE.match(text):
        return "legacy"
    return "unknown"


def _merge_main_control_meta(
    target: DiscoveredProject, raw_title: str | None
) -> None:
    clean_title = str(raw_title or "").strip()
    if not clean_title:
        return
    new_gen = classify_main_control_title(clean_title)
    new_rank = _GENERATION_PRIORITY.get(new_gen, 0)
    cur_rank = _GENERATION_PRIORITY.get(target.main_control_generation, 0)
    if new_rank > cur_rank or (new_rank == cur_rank and new_rank > 0 and not target.main_control_title):
        target.main_control_generation = new_gen
        target.main_control_title = clean_title
    elif not target.main_control_title and cur_rank == 0:
        target.main_control_title = clean_title


def load_calc_module() -> ModuleType:
    """Load `dsh/scripts/ceo_progress_calc.py` read-only as a Python module."""
    global _CALC_MODULE
    if _CALC_MODULE is not None:
        return _CALC_MODULE
    with _CALC_LOCK:
        if _CALC_MODULE is not None:
            return _CALC_MODULE
        if not CALC_SCRIPT_PATH.exists():
            raise FileNotFoundError(
                f"Expected progress calculator at {CALC_SCRIPT_PATH}"
            )
        spec = importlib.util.spec_from_file_location(
            "ceo_progress_calc_readonly", str(CALC_SCRIPT_PATH)
        )
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to load spec from {CALC_SCRIPT_PATH}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _CALC_MODULE = mod
        return mod


def canonical_root(path: str | Path) -> str:
    """Normalize a project root path via `os.path.realpath` and strip trailing `/`."""
    raw = str(path).strip()
    if not raw or "\x00" in raw:
        raise ValueError("Invalid project path")
    expanded = os.path.expanduser(raw)
    real = os.path.realpath(expanded)
    if len(real) > 1:
        real = real.rstrip("/")
    return real


def now_iso_local() -> str:
    """Return current local ISO-8601 timestamp (+08:00 default)."""
    return datetime.now(DEFAULT_TZ).isoformat(timespec="seconds")


def _register_candidate(
    registry: dict[str, DiscoveredProject],
    raw_root: str,
    name: str,
    source: str,
    name_priority: int,
    *,
    registry_updated_at: str | None = None,
    main_thread_id: str | None = None,
    main_session_id: str | None = None,
    main_control_title: str | None = None,
) -> None:
    try:
        canon = canonical_root(raw_root)
    except ValueError:
        return
    clean_name = (name or "").strip() or Path(canon).name or canon

    existing = registry.get(canon)
    if existing is None:
        item = DiscoveredProject(
            root=canon,
            display_name=clean_name,
            sources=[source],
            registry_updated_at=registry_updated_at or None,
            main_thread_id=main_thread_id or None,
            main_session_id=main_session_id or None,
            _name_priority=name_priority if (name or "").strip() else 99,
        )
        _merge_main_control_meta(item, main_control_title)
        registry[canon] = item
        return

    if source not in existing.sources:
        existing.sources.append(source)
    if (name or "").strip() and name_priority < existing._name_priority:
        existing.display_name = clean_name
        existing._name_priority = name_priority
    if main_thread_id and not existing.main_thread_id:
        existing.main_thread_id = main_thread_id
    if main_session_id and not existing.main_session_id:
        existing.main_session_id = main_session_id
    if registry_updated_at and (
        not existing.registry_updated_at or registry_updated_at > existing.registry_updated_at
    ):
        existing.registry_updated_at = registry_updated_at
    _merge_main_control_meta(existing, main_control_title)


def _read_registry_json(
    path: Path | None,
    source: str,
    name_priority: int,
    registry: dict[str, DiscoveredProject],
    warnings: list[str],
) -> None:
    if path is None or not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        warnings.append(f"读取注册表 {path} 失败：{exc}")
        return
    items = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(items, list):
        warnings.append(f"注册表 {path} 缺少 projects 列表")
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("enabled") is False:
            continue
        raw_root = str(item.get("root") or "").strip()
        if not raw_root:
            continue
        _register_candidate(
            registry,
            raw_root,
            str(item.get("project") or ""),
            source,
            name_priority,
            registry_updated_at=str(item.get("updated_at") or "") or None,
            main_thread_id=str(item.get("main_thread_id") or "") or None,
            main_session_id=str(item.get("main_session_id") or "") or None,
            main_control_title=str(item.get("title") or "") or None,
        )


def _read_t3_sqlite_projects(
    db_path: Path | None,
    registry: dict[str, DiscoveredProject],
    warnings: list[str],
) -> None:
    if db_path is None or not db_path.exists():
        return
    scratch_canon = canonical_root(Path.home() / ".t3" / "scratch")
    conn: sqlite3.Connection | None = None
    thread_meta_by_project: dict[str, tuple[str, str, str]] = {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
        rows = conn.execute(
            """
            SELECT project_id, title, workspace_root
            FROM projection_projects
            WHERE deleted_at IS NULL AND archived_at IS NULL
            """
        ).fetchall()
        # Optional enrichment from live T3 threads table (ignore cleanly if absent in minimal DBs)
        for table_name in ("orchestration_v2_projection_threads", "projection_threads"):
            try:
                t_rows = conn.execute(
                    f"""
                    SELECT project_id, thread_id, title
                    FROM {table_name}
                    WHERE deleted_at IS NULL AND archived_at IS NULL
                    ORDER BY updated_at DESC
                    """
                ).fetchall()
            except sqlite3.Error:
                continue
            for proj_id, thread_id, thread_title in t_rows:
                pid = str(proj_id or "").strip()
                t_title = str(thread_title or "").strip()
                if not pid or not t_title:
                    continue
                gen = classify_main_control_title(t_title)
                if gen == "unknown":
                    continue
                cur = thread_meta_by_project.get(pid)
                if cur is None or _GENERATION_PRIORITY[gen] > _GENERATION_PRIORITY[cur[0]]:
                    thread_meta_by_project[pid] = (gen, t_title, str(thread_id or "").strip())
    except Exception as exc:
        warnings.append(f"只读查询 T3 项目库 {db_path} 失败：{exc}")
        return
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    for project_id, title, workspace_root in rows:
        raw_root = str(workspace_root or "").strip()
        if not raw_root:
            continue
        try:
            canon = canonical_root(raw_root)
        except ValueError:
            continue
        if canon == scratch_canon:
            continue
        state_file = Path(canon) / "ops" / "ceo" / "weekly-state.json"
        truth_board_file = Path(canon) / "ops" / "ceo" / "truth-board.md"
        t_meta = thread_meta_by_project.get(str(project_id or "").strip())
        mc_gen = t_meta[0] if t_meta else "unknown"
        mc_title = t_meta[1] if t_meta else None
        mc_thread_id = t_meta[2] if t_meta else None
        if (
            canon in registry
            or state_file.exists()
            or truth_board_file.exists()
            or mc_gen == "v3"
        ):
            _register_candidate(
                registry,
                canon,
                str(title or ""),
                "t3_project",
                name_priority=2,
                main_thread_id=mc_thread_id,
                main_control_title=mc_title,
            )


def _scan_extra_dirs_for_weekly_state(
    scan_dirs: list[Path] | None,
    registry: dict[str, DiscoveredProject],
) -> None:
    if not scan_dirs:
        return
    for base in scan_dirs:
        if not base.exists() or not base.is_dir():
            continue
        try:
            children = list(base.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or child.name.startswith("."):
                continue
            state_file = child / "ops" / "ceo" / "weekly-state.json"
            truth_board_file = child / "ops" / "ceo" / "truth-board.md"
            if state_file.exists() or truth_board_file.exists():
                _register_candidate(
                    registry,
                    str(child),
                    child.name,
                    "local_scan",
                    name_priority=5,
                )


def discover_projects(
    config: CollectorConfig,
) -> tuple[dict[str, DiscoveredProject], list[str]]:
    """Discover and deduplicate managed projects across T3/DSH registries & T3 projects."""
    registry: dict[str, DiscoveredProject] = {}
    warnings: list[str] = []

    _read_registry_json(
        config.t3_registry_path, "t3_registry", 1, registry, warnings
    )
    _read_registry_json(
        config.dsh_registry_path, "dsh_registry", 3, registry, warnings
    )
    _read_t3_sqlite_projects(config.t3_db_path, registry, warnings)
    _scan_extra_dirs_for_weekly_state(config.extra_scan_dirs, registry)

    return registry, warnings


def load_proactive_controls(
    config_path: Path | None,
) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Load `~/.t3/project-proactive-controls.json` read-only, normalizing keys."""
    if config_path is None or not config_path.exists():
        return {}, None
    try:
        raw_text = config_path.read_text(encoding="utf-8")
        if not raw_text.strip():
            return {}, None
        data = json.loads(raw_text)
    except Exception as exc:
        return {}, f"主动推进控制文件 {config_path} 解析失败（已回退默认开启）：{exc}"

    if not isinstance(data, dict):
        return {}, f"主动推进控制文件 {config_path} 根结构不是对象（已回退默认开启）"

    raw_projects = data.get("projects")
    if raw_projects is None:
        return {}, None
    if not isinstance(raw_projects, dict):
        return {}, f"主动推进控制文件 {config_path} 缺少合法 projects 映射（已回退默认开启）"

    normalized: dict[str, dict[str, Any]] = {}
    for raw_key, entry in raw_projects.items():
        if not isinstance(entry, dict):
            continue
        try:
            canon = canonical_root(raw_key)
        except ValueError:
            continue
        if isinstance(entry.get("proactive_enabled"), bool):
            normalized[canon] = dict(entry)
    return normalized, None


def set_proactive_control(
    config: CollectorConfig,
    project_root: str,
    proactive_enabled: bool,
    *,
    updated_by: str = "goals-dashboard",
) -> dict[str, Any]:
    """Validate and atomically update a managed project's proactive toggle."""
    if not isinstance(project_root, str) or not project_root.strip():
        raise InvalidProactivePayloadError("project_root 必须为非空路径字符串")
    if not isinstance(proactive_enabled, bool):
        raise InvalidProactivePayloadError("proactive_enabled 必须为布尔值 true 或 false")
    if config.proactive_config_path is None:
        raise ProactiveConfigError("未配置主动推进控制文件路径")

    try:
        canon = canonical_root(project_root)
    except ValueError as exc:
        raise InvalidProactivePayloadError(f"project_root 路径非法：{exc}") from exc

    discovered, _ = discover_projects(config)
    target = discovered.get(canon)
    if target is None:
        raise UnmanagedProjectError(
            f"路径未在受管项目清单中，拒绝写入：{canon}"
        )

    config_path = config.proactive_config_path
    now_iso = now_iso_local()

    with _PROACTIVE_WRITE_LOCK:
        projects_map: dict[str, dict[str, Any]] = {}
        if config_path.exists():
            raw_text = config_path.read_text(encoding="utf-8")
            if raw_text.strip():
                try:
                    existing = json.loads(raw_text)
                except Exception as exc:
                    raise ProactiveConfigError(
                        f"现有控制文件 {config_path} JSON 损坏，已中止写入以防覆盖：{exc}"
                    ) from exc
                if not isinstance(existing, dict):
                    raise ProactiveConfigError(
                        f"现有控制文件 {config_path} 根结构非法，已中止写入"
                    )
                raw_projects = existing.get("projects") or {}
                if not isinstance(raw_projects, dict):
                    raise ProactiveConfigError(
                        f"现有控制文件 {config_path} projects 字段非法，已中止写入"
                    )
                for k, v in raw_projects.items():
                    if not isinstance(v, dict):
                        continue
                    try:
                        ck = canonical_root(k)
                    except ValueError:
                        continue
                    projects_map[ck] = dict(v)

        entry = dict(projects_map.get(canon) or {})
        entry["project_name"] = target.display_name
        entry["proactive_enabled"] = proactive_enabled
        entry["updated_at"] = now_iso
        entry["updated_by"] = updated_by
        projects_map[canon] = entry

        payload = {
            "version": 1,
            "updated_at": now_iso,
            "projects": projects_map,
        }

        config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(config_path.parent),
                prefix=".project-proactive-controls.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = tmp_file.name
                json.dump(payload, tmp_file, ensure_ascii=False, indent=2)
                tmp_file.write("\n")
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, config_path)
            tmp_path = None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    return {
        "project_root": canon,
        "project_name": target.display_name,
        "proactive_enabled": proactive_enabled,
        "proactive_source": "explicit",
        "updated_at": now_iso,
        "updated_by": updated_by,
        "config_path": str(config_path),
    }


def _clean_md_line(text: str) -> str:
    s = _MD_LINK_RE.sub(r"\1", text)
    s = s.replace("**", "").replace("__", "").replace("`", "")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 180:
        s = s[:177] + "..."
    return s


def extract_ledger_summary(ledger_path: Path) -> dict[str, Any] | None:
    """Read-only extraction of the latest section heading & key bullets from weekly-ledger.md."""
    if not ledger_path.exists() or not ledger_path.is_file():
        return None
    try:
        with ledger_path.open("r", encoding="utf-8", errors="replace") as fh:
            content = fh.read(131072)
    except OSError:
        return None
    if not content.strip():
        return None

    lines = content.splitlines()
    section_starts = [
        idx for idx, line in enumerate(lines) if line.startswith("## ")
    ]
    start_idx = section_starts[-1] if section_starts else 0
    section_lines = lines[start_idx:]

    heading = ""
    highlights: list[str] = []
    for raw in section_lines:
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("## ") and not heading:
            heading = _clean_md_line(stripped[3:])
            continue
        if stripped.startswith(("#", ">", "|", "---", "```")):
            continue
        if stripped.startswith(("- ", "* ")):
            cleaned = _clean_md_line(stripped[2:])
        else:
            cleaned = _clean_md_line(stripped)
        if cleaned:
            highlights.append(cleaned)
        if len(highlights) >= 4:
            break

    if not heading and not highlights:
        return None
    try:
        mtime_iso = datetime.fromtimestamp(
            ledger_path.stat().st_mtime, tz=DEFAULT_TZ
        ).isoformat(timespec="seconds")
    except OSError:
        mtime_iso = None
    return {
        "heading": heading or "最新台账摘要",
        "highlights": highlights,
        "mtime": mtime_iso,
        "path": str(ledger_path),
    }


def _clean_truth_line(text: str, *, max_len: int = 140) -> str:
    s = _MD_LINK_RE.sub(r"\1", text)
    s = s.replace("**", "").replace("__", "").replace("`", "")
    s = "".join(ch for ch in s if ord(ch) >= 0x20 and ord(ch) != 0x7F)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        s = s[: max_len - 3].rstrip() + "..."
    return s


def _classify_truth_heading(heading_text: str) -> str:
    out_match = _TRUTH_OUTCOME_HEADING_RE.search(heading_text)
    pit_match = _TRUTH_PITFALL_HEADING_RE.search(heading_text)
    blk_match = _TRUTH_BLOCKER_HEADING_RE.search(heading_text)
    matches = []
    if out_match:
        matches.append((out_match.start(), "outcome"))
    if pit_match:
        matches.append((pit_match.start(), "pitfall"))
    if blk_match:
        matches.append((blk_match.start(), "blocker"))
    if not matches:
        return "other"
    matches.sort(key=lambda pair: pair[0])
    return matches[0][1]


def extract_truth_board(truth_board_path: Path) -> dict[str, Any] | None:
    """Strictly read-only parser for `<project_root>/ops/ceo/truth-board.md`.

    Extracts compact plain-text bullet points for Outcome and Blockers/Pitfalls
    (falling back to top highlights for custom headings). Returns None cleanly
    when absent, empty, or unreadable.
    """
    if not truth_board_path.exists() or not truth_board_path.is_file():
        return None
    try:
        with truth_board_path.open("r", encoding="utf-8", errors="replace") as fh:
            content = fh.read(131072)
    except OSError:
        return None
    if not content.strip():
        return None

    lines = content.splitlines()
    title = ""
    explicit_updated = ""
    current_bucket = "other"
    in_code_fence = False

    outcomes: list[str] = []
    blockers_only: list[str] = []
    pitfalls_only: list[str] = []
    other_items: list[str] = []
    seen_per_bucket: dict[str, set[str]] = {
        "outcome": set(),
        "blocker": set(),
        "pitfall": set(),
        "other": set(),
    }

    def _add_point(bucket: str, text: str) -> None:
        cleaned = _clean_truth_line(text)
        if not cleaned or cleaned in seen_per_bucket[bucket]:
            return
        if bucket == "outcome":
            target_list, cap = outcomes, 3
        elif bucket == "blocker":
            target_list, cap = blockers_only, 3
        elif bucket == "pitfall":
            target_list, cap = pitfalls_only, 3
        else:
            target_list, cap = other_items, 4
        if len(target_list) >= cap:
            return
        seen_per_bucket[bucket].add(cleaned)
        target_list.append(cleaned)

    total_lines = len(lines)
    idx = 0
    while idx < total_lines:
        stripped = lines[idx].strip()
        idx += 1

        if stripped.startswith(("```", "~~~")):
            in_code_fence = not in_code_fence
            continue
        if in_code_fence or not stripped or stripped.startswith("---"):
            continue

        if stripped.startswith("# ") and not title:
            title = _clean_truth_line(stripped[2:], max_len=80)
            continue

        if stripped.startswith("##"):
            heading_body = stripped.lstrip("#").strip()
            current_bucket = _classify_truth_heading(heading_body)
            continue

        if stripped.startswith(">"):
            quote_body = stripped.lstrip(">").strip()
            upd_m = _TRUTH_UPDATED_RE.search(quote_body)
            if upd_m and not explicit_updated:
                explicit_updated = _clean_truth_line(upd_m.group(1), max_len=48)
            continue

        # Handle compact Markdown tables (skip header row before separator & separator itself)
        if stripped.startswith("|") and stripped.endswith("|"):
            if _TABLE_SEP_RE.match(stripped):
                continue
            next_line = lines[idx].strip() if idx < total_lines else ""
            if next_line and _TABLE_SEP_RE.match(next_line):
                continue
            cells = [
                _clean_truth_line(c, max_len=60)
                for c in stripped.strip("|").split("|")
            ]
            cells = [c for c in cells if c and c not in ("—", "-", "N/A")]
            if cells:
                compact_cells = cells[:3]
                row_text = (
                    f"{compact_cells[0]}：{' · '.join(compact_cells[1:])}"
                    if len(compact_cells) >= 2
                    else compact_cells[0]
                )
                _add_point(current_bucket, row_text)
            continue

        bullet_text: str | None = None
        if stripped.startswith(("- ", "* ", "• ")):
            bullet_text = stripped[2:].strip()
        elif _ORDERED_BULLET_RE.match(stripped):
            bullet_text = _ORDERED_BULLET_RE.sub("", stripped, count=1).strip()

        candidate = bullet_text if bullet_text is not None else stripped
        upd_m = _TRUTH_UPDATED_RE.match(_clean_truth_line(candidate, max_len=140))
        if upd_m and not explicit_updated:
            explicit_updated = _clean_truth_line(upd_m.group(1), max_len=48)
            continue

        _add_point(current_bucket, candidate)

    # Combine blockers & pitfalls compactly (preserve both when both exist, max 4 total)
    blockers: list[str] = []
    if blockers_only and pitfalls_only:
        blockers.extend(blockers_only[:2])
        for item in pitfalls_only:
            if item not in blockers and len(blockers) < 4:
                blockers.append(item)
        for item in blockers_only[2:]:
            if item not in blockers and len(blockers) < 4:
                blockers.append(item)
    else:
        blockers = (blockers_only + pitfalls_only)[:4]

    fallback_highlights = other_items if (not outcomes and not blockers) else []
    total_items = len(outcomes) + len(blockers) + len(fallback_highlights)
    if total_items == 0:
        return None

    try:
        mtime_iso = datetime.fromtimestamp(
            truth_board_path.stat().st_mtime, tz=DEFAULT_TZ
        ).isoformat(timespec="seconds")
    except OSError:
        mtime_iso = None

    return {
        "title": title or "一页纸真相板",
        "outcomes": outcomes,
        "blockers_and_pitfalls": blockers,
        "highlights": fallback_highlights,
        "updated_at": explicit_updated or mtime_iso or "",
        "mtime": mtime_iso,
        "path": str(truth_board_path),
        "total_items": total_items,
    }


def sanitize_external_url(raw_url: Any) -> str | None:
    """Strictly allow only well-formed http:// or https:// URLs (prevents XSS schemes)."""
    if not isinstance(raw_url, str):
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in cleaned):
        return None
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if not parsed.netloc or not parsed.hostname:
        return None
    return cleaned


def _parse_completed_ts(raw_ts: str) -> float:
    if not raw_ts:
        return 0.0
    text = raw_ts.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=DEFAULT_TZ)
    return dt.timestamp()


def _normalize_deliverable_item(
    raw: Any, *, source: str
) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None

    thread_id = str(raw.get("thread_id") or "").strip()
    thread_title = str(raw.get("thread_title") or "").strip()
    thread_link = sanitize_external_url(raw.get("thread_link")) or ""
    task_id = str(raw.get("task_id") or "").strip()
    summary = re.sub(r"\s+", " ", str(raw.get("summary") or "")).strip()
    if len(summary) > 200:
        summary = summary[:197] + "..."
    completed_at = str(raw.get("completed_at") or "").strip()

    safe_links: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    raw_links = raw.get("links")
    if isinstance(raw_links, list):
        for entry in raw_links:
            if not isinstance(entry, dict):
                continue
            safe_url = sanitize_external_url(entry.get("url"))
            if not safe_url or safe_url in seen_urls:
                continue
            seen_urls.add(safe_url)
            raw_label = re.sub(r"\s+", " ", str(entry.get("label") or "")).strip()
            if not raw_label:
                raw_label = urlparse(safe_url).hostname or "查看链接"
            if len(raw_label) > 48:
                raw_label = raw_label[:45] + "..."
            safe_links.append({"label": raw_label, "url": safe_url})

    if not summary and not task_id and not safe_links:
        return None

    return {
        "thread_id": thread_id,
        "thread_title": thread_title,
        "thread_link": thread_link,
        "task_id": task_id,
        "summary": summary,
        "links": safe_links,
        "completed_at": completed_at,
        "source": source,
    }


def load_recent_deliverables(
    deliverables_path: Path | None,
) -> tuple[dict[str, list[dict[str, Any]]], str | None]:
    """Read `~/.t3/recent-deliverables.json` strictly read-only with graceful degradation."""
    if deliverables_path is None or not deliverables_path.exists():
        return {}, None
    try:
        raw_text = deliverables_path.read_text(encoding="utf-8")
        if not raw_text.strip():
            return {}, None
        data = json.loads(raw_text)
    except Exception as exc:
        return {}, f"最近交付汇总文件 {deliverables_path} 解析失败（已降级为空）：{exc}"

    if not isinstance(data, dict):
        return {}, f"最近交付汇总文件 {deliverables_path} 根结构不是对象（已降级为空）"

    raw_projects = data.get("projects")
    if raw_projects is None:
        return {}, None
    if not isinstance(raw_projects, dict):
        return {}, f"最近交付汇总文件 {deliverables_path} 缺少合法 projects 映射（已降级为空）"

    normalized: dict[str, list[dict[str, Any]]] = {}
    for raw_key, raw_list in raw_projects.items():
        if not isinstance(raw_list, list):
            continue
        try:
            canon = canonical_root(raw_key)
        except ValueError:
            continue
        bucket = normalized.setdefault(canon, [])
        for item in raw_list:
            norm = _normalize_deliverable_item(item, source="recent_deliverables")
            if norm is not None:
                bucket.append(norm)
    return normalized, None


def merge_project_deliverables(
    shared_items: list[dict[str, Any]] | None,
    state_raw_items: Any,
    *,
    limit: int = MAX_DELIVERABLES_PER_PROJECT,
) -> list[dict[str, Any]]:
    """Merge & deduplicate recent deliverables from shared file and weekly-state.json."""
    combined: list[dict[str, Any]] = []
    if shared_items:
        combined.extend(shared_items)
    if isinstance(state_raw_items, list):
        for raw in state_raw_items:
            norm = _normalize_deliverable_item(raw, source="weekly_state")
            if norm is not None:
                combined.append(norm)

    if not combined:
        return []

    deduped: list[dict[str, Any]] = []
    index_by_key: dict[tuple[str, ...], int] = {}

    for item in combined:
        task_lower = item["task_id"].lower()
        summary = item["summary"]
        thread_id = item["thread_id"]
        completed_at = item["completed_at"]

        if task_lower and summary:
            key: tuple[str, ...] = ("task_summary", task_lower, summary)
        elif thread_id and completed_at:
            key = ("thread_ts", thread_id, completed_at, summary)
        else:
            key = ("fallback", task_lower, thread_id, completed_at, summary)

        existing_idx = index_by_key.get(key)
        if existing_idx is None:
            index_by_key[key] = len(deduped)
            deduped.append(
                {
                    **item,
                    "links": list(item["links"]),
                }
            )
            continue

        existing = deduped[existing_idx]
        seen_urls = {lnk["url"] for lnk in existing["links"]}
        for lnk in item["links"]:
            if lnk["url"] not in seen_urls:
                existing["links"].append(lnk)
                seen_urls.add(lnk["url"])
        for field_name in ("thread_id", "thread_title", "thread_link", "task_id", "completed_at"):
            if not existing[field_name] and item[field_name]:
                existing[field_name] = item[field_name]

    deduped.sort(
        key=lambda d: (_parse_completed_ts(d["completed_at"]), d["completed_at"]),
        reverse=True,
    )
    return deduped[:limit]


def _format_objective_payload(
    obj: dict[str, Any], calc: ModuleType
) -> dict[str, Any]:
    weight = float(obj.get("weight", 0.0))
    krs_raw = obj.get("key_results") or []
    krs_out: list[dict[str, Any]] = []
    completed_krs = 0
    for kr in krs_raw:
        if not isinstance(kr, dict):
            continue
        kr_rate = float(kr.get("completion_rate", 0.0))
        if kr_rate >= 100.0:
            completed_krs += 1
        unit = str(kr.get("unit") or "").strip()
        base_str = calc.format_num(kr.get("baseline", 0))
        curr_str = calc.format_num(kr.get("current", 0))
        target_str = calc.format_num(kr.get("target", 0))
        unit_suffix = f" {unit}" if unit else ""
        krs_out.append(
            {
                "id": str(kr.get("id") or ""),
                "title": str(kr.get("title") or ""),
                "metric": str(kr.get("metric") or ""),
                "weight": float(kr.get("weight", 0.0)),
                "weight_pct": round(float(kr.get("weight", 0.0)) * 100.0, 1),
                "baseline": kr.get("baseline", 0),
                "target": kr.get("target", 0),
                "current": kr.get("current", 0),
                "unit": unit,
                "value_text": f"{curr_str} / {target_str}{unit_suffix}",
                "baseline_text": f"{base_str}{unit_suffix}",
                "completion_rate": round(kr_rate, 2),
                "evidence": str(kr.get("evidence") or "").strip(),
            }
        )

    unit = str(obj.get("unit") or "").strip()
    scoring_mode = str(obj.get("scoring_mode") or ("key_results" if krs_out else "direct"))
    obj_rate = float(obj.get("completion_rate", 0.0))

    if krs_out and unit in ("", "kr_weighted_pct", "%"):
        value_text = f"{completed_krs}/{len(krs_out)} KR 达标"
    else:
        curr_str = calc.format_num(obj.get("current", 0))
        target_str = calc.format_num(obj.get("target", 100))
        unit_suffix = f" {unit}" if unit and unit != "kr_weighted_pct" else ""
        value_text = f"{curr_str} / {target_str}{unit_suffix}"

    tracker = dict(obj.get("stagnation_tracker") or {})
    return {
        "id": str(obj.get("id") or "?"),
        "title": str(obj.get("title") or "(未命名目标)"),
        "weight": weight,
        "weight_pct": round(weight * 100.0, 1),
        "scoring_mode": scoring_mode,
        "baseline": obj.get("baseline", 0),
        "target": obj.get("target", 100),
        "current": obj.get("current", 0),
        "unit": unit,
        "value_text": value_text,
        "completion_rate": round(obj_rate, 2),
        "weighted_contribution": round(float(obj.get("weighted_contribution", 0.0)), 2),
        "stagnation": {
            "breaker_status": str(tracker.get("breaker_status") or "observing"),
            "stagnation_hours": float(tracker.get("stagnation_hours", 0.0)),
            "observation_window_hours": float(tracker.get("observation_window_hours", 48.0)),
            "strategy_name": str(tracker.get("strategy_name") or ""),
            "pivot_plan": str(tracker.get("pivot_plan") or ""),
        },
        "key_results": krs_out,
    }


def evaluate_project(
    item: DiscoveredProject,
    proactive_entry: dict[str, Any] | None,
    calc: ModuleType,
    *,
    shared_deliverables: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
) -> dict[str, Any]:
    """Read-only evaluation of one project's weekly-state.json + ledger + proactive status."""
    root_path = Path(item.root)
    root_exists = root_path.exists()
    state_path = root_path / "ops" / "ceo" / "weekly-state.json"
    ledger_path = root_path / "ops" / "ceo" / "weekly-ledger.md"
    truth_board_path = root_path / "ops" / "ceo" / "truth-board.md"
    truth_board = extract_truth_board(truth_board_path) if root_exists else None
    mc_gen = item.main_control_generation or "unknown"
    mc_gen_label = MAIN_CONTROL_GENERATION_LABELS.get(mc_gen, "未标注")
    mc_title = item.main_control_title or ""

    if proactive_entry is not None and isinstance(
        proactive_entry.get("proactive_enabled"), bool
    ):
        proactive_enabled = proactive_entry["proactive_enabled"]
        proactive_source = "explicit"
        proactive_updated_at = proactive_entry.get("updated_at")
        proactive_updated_by = proactive_entry.get("updated_by")
    else:
        proactive_enabled = True
        proactive_source = "default"
        proactive_updated_at = None
        proactive_updated_by = None

    state_exists = state_path.exists()
    state_mtime: str | None = None
    if state_exists:
        try:
            state_mtime = datetime.fromtimestamp(
                state_path.stat().st_mtime, tz=DEFAULT_TZ
            ).isoformat(timespec="seconds")
        except OSError:
            state_mtime = None

    raw_state: dict[str, Any] | None = None
    error_detail: str | None = None
    parse_error_status: str | None = None
    result: dict[str, Any] | None = None

    if not state_exists:
        result = calc.build_missing_state_result(
            state_path, as_of_override=as_of_override
        )
    else:
        try:
            raw_text = state_path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            parse_error_status = "invalid_json"
            error_detail = f"weekly-state.json JSON 解析失败（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}"
        except Exception as exc:
            parse_error_status = "invalid_json"
            error_detail = f"读取 weekly-state.json 失败：{exc}"
        else:
            if not isinstance(parsed, dict):
                parse_error_status = "invalid_state"
                error_detail = "weekly-state.json 根节点必须为 JSON 对象"
            else:
                raw_state = parsed
                try:
                    result, _warnings = calc.evaluate_state(
                        raw_state, as_of_override=as_of_override
                    )
                except Exception as exc:
                    parse_error_status = "invalid_state"
                    error_detail = f"weekly-state.json 结构或指标字段异常：{exc}"

    if parse_error_status is not None or result is None:
        as_of_dt = (
            calc.parse_iso_datetime(as_of_override, DEFAULT_TZ)
            if as_of_override
            else datetime.now(DEFAULT_TZ)
        )
        week_info = calc.current_calendar_week_info(as_of_dt)
        goal_status = parse_error_status or "invalid_state"
        deliverables = merge_project_deliverables(shared_deliverables, None)
        return {
            "id": item.root,
            "name": item.display_name,
            "state_project_slug": "",
            "root": item.root,
            "root_exists": root_exists,
            "state_path": str(state_path),
            "state_exists": state_exists,
            "sources": item.sources,
            "source_labels": [SOURCE_LABELS.get(s, s) for s in item.sources],
            "main_control_generation": mc_gen,
            "main_control_generation_label": mc_gen_label,
            "main_control_title": mc_title,
            "goals_ready": False,
            "goal_status": goal_status,
            "goal_status_short": GOAL_STATUS_SHORT_LABELS.get(goal_status, goal_status),
            "goal_status_label": error_detail or "账本文件损坏或格式无效",
            "goal_issues": [goal_status],
            "goal_issue_reasons": [error_detail or "账本文件损坏或格式无效"],
            "error_detail": error_detail,
            "week_id": "",
            "period": "",
            "current_iso_week": week_info["iso_week"],
            "current_week_period": week_info["period"],
            "phase": "",
            "week_status": "",
            "delivery_mode": "",
            "weighted_completion_rate": None,
            "elapsed_week_ratio": week_info["elapsed_week_ratio"],
            "schedule_delta": None,
            "current_cadence_tier": "",
            "recommended_cadence_tier": "pending_goals",
            "cadence_tier_display": "pending_goals",
            "cadence_tier_label": CADENCE_SHORT_LABELS["pending_goals"],
            "cadence_change_needed": False,
            "tier_reasons": [error_detail or "请先修复 ops/ceo/weekly-state.json"],
            "ops_health": {},
            "stagnation_breakers_tripped": [],
            "warnings": [],
            "objectives": [],
            "truth_board": truth_board,
            "recent_deliverables": deliverables,
            "updated_at": state_mtime,
            "state_mtime": state_mtime,
            "ledger_summary": extract_ledger_summary(ledger_path),
            "proactive_enabled": proactive_enabled,
            "proactive_source": proactive_source,
            "proactive_updated_at": proactive_updated_at,
            "proactive_updated_by": proactive_updated_by,
        }

    summary = result.get("summary") or {}
    goal_status = str(summary.get("goal_status") or "missing_state_file")
    goals_ready = bool(summary.get("goals_ready"))
    goal_issues = list(summary.get("goal_issues") or [])
    goal_reasons = list(summary.get("goal_issue_reasons") or [])
    if not root_exists and goal_status == "missing_state_file":
        goal_reasons = [f"项目目录不存在：{item.root}"]

    state_slug = str(summary.get("project") or (raw_state or {}).get("project") or "").strip()
    display_name = item.display_name
    if item._name_priority >= 5 and raw_state:
        state_name = str(raw_state.get("project_name") or raw_state.get("project") or "").strip()
        if state_name:
            display_name = state_name

    cur_tier = str(summary.get("current_cadence_tier") or "").strip()
    rec_tier = str(summary.get("recommended_cadence_tier") or "pending_goals").strip()
    effective_tier = cur_tier or rec_tier or "pending_goals"
    if not goals_ready and effective_tier not in ("sprint", "cruise", "autopilot", "paused"):
        effective_tier = "pending_goals"

    objectives = [
        _format_objective_payload(obj, calc)
        for obj in (result.get("objectives") or [])
        if isinstance(obj, dict)
    ]

    recorded_updated_at = (
        str((raw_state or {}).get("updated_at") or "").strip()
        or state_mtime
        or item.registry_updated_at
    )
    deliverables = merge_project_deliverables(
        shared_deliverables,
        (raw_state or {}).get("recent_deliverables"),
    )

    return {
        "id": item.root,
        "name": display_name,
        "state_project_slug": state_slug,
        "root": item.root,
        "root_exists": root_exists,
        "state_path": str(state_path),
        "state_exists": state_exists,
        "sources": item.sources,
        "source_labels": [SOURCE_LABELS.get(s, s) for s in item.sources],
        "main_control_generation": mc_gen,
        "main_control_generation_label": mc_gen_label,
        "main_control_title": mc_title,
        "goals_ready": goals_ready,
        "goal_status": goal_status,
        "goal_status_short": GOAL_STATUS_SHORT_LABELS.get(goal_status, goal_status),
        "goal_status_label": calc.GOAL_STATUS_LABELS.get(goal_status, goal_status),
        "goal_issues": goal_issues,
        "goal_issue_reasons": goal_reasons,
        "error_detail": None,
        "week_id": str(summary.get("week_id") or ""),
        "period": str(summary.get("period") or ""),
        "current_iso_week": str(summary.get("current_iso_week") or ""),
        "current_week_period": str(summary.get("current_week_period") or ""),
        "phase": str(summary.get("phase") or ""),
        "week_status": str((raw_state or {}).get("week_status") or ""),
        "delivery_mode": str((raw_state or {}).get("delivery_mode") or ""),
        "weighted_completion_rate": summary.get("weighted_completion_rate"),
        "elapsed_week_ratio": summary.get("elapsed_week_ratio"),
        "schedule_delta": summary.get("schedule_delta"),
        "current_cadence_tier": cur_tier,
        "recommended_cadence_tier": rec_tier,
        "cadence_tier_display": effective_tier,
        "cadence_tier_label": CADENCE_SHORT_LABELS.get(effective_tier, effective_tier),
        "cadence_change_needed": bool(summary.get("cadence_change_needed")),
        "tier_reasons": list(summary.get("tier_reasons") or []),
        "ops_health": dict(summary.get("ops_health") or {}),
        "stagnation_breakers_tripped": list(
            summary.get("stagnation_breakers_tripped") or []
        ),
        "warnings": list(summary.get("warnings") or []),
        "objectives": objectives,
        "truth_board": truth_board,
        "recent_deliverables": deliverables,
        "updated_at": recorded_updated_at,
        "state_mtime": state_mtime,
        "ledger_summary": extract_ledger_summary(ledger_path) if state_exists else None,
        "proactive_enabled": proactive_enabled,
        "proactive_source": proactive_source,
        "proactive_updated_at": proactive_updated_at,
        "proactive_updated_by": proactive_updated_by,
    }


def _default_project_sort_key(project: dict[str, Any]) -> tuple[Any, ...]:
    goals_ready = project["goals_ready"]
    proactive_rank = 0 if project["proactive_enabled"] else 1
    if goals_ready:
        rate = project.get("weighted_completion_rate")
        rate_val = float(rate) if isinstance(rate, (int, float)) else -1.0
        return (0, proactive_rank, -rate_val, project["name"].lower())

    status_order = {
        "invalid_json": 0,
        "invalid_state": 1,
        "stale_week": 2,
        "unconfirmed_goals": 3,
        "empty_goals": 4,
        "missing_state_file": 5,
    }
    st_rank = status_order.get(project["goal_status"], 9)
    return (1, st_rank, proactive_rank, project["name"].lower())


def collect_dashboard_snapshot(
    config: CollectorConfig,
    *,
    as_of_override: str | None = None,
) -> dict[str, Any]:
    """Collect a fresh, zero-cache real-time snapshot across all discovered projects."""
    started = time.perf_counter()
    calc = load_calc_module()

    as_of_dt = (
        calc.parse_iso_datetime(as_of_override, DEFAULT_TZ)
        if as_of_override
        else datetime.now(DEFAULT_TZ)
    )
    week_info = calc.current_calendar_week_info(as_of_dt)

    discovered, discovery_warnings = discover_projects(config)
    proactive_map, proactive_warning = load_proactive_controls(
        config.proactive_config_path
    )
    deliverables_map, deliverables_warning = load_recent_deliverables(
        config.deliverables_path
    )

    projects = [
        evaluate_project(
            item,
            proactive_map.get(canon),
            calc,
            shared_deliverables=deliverables_map.get(canon),
            as_of_override=as_of_override,
        )
        for canon, item in discovered.items()
    ]
    projects.sort(key=_default_project_sort_key)

    active_projects = [p for p in projects if p["goals_ready"]]
    missing_projects = [p for p in projects if not p["goals_ready"]]
    proactive_enabled_count = sum(1 for p in projects if p["proactive_enabled"])
    proactive_paused_count = len(projects) - proactive_enabled_count
    active_proactive_count = sum(
        1 for p in active_projects if p["proactive_enabled"]
    )

    active_rates = [
        float(p["weighted_completion_rate"])
        for p in active_projects
        if isinstance(p.get("weighted_completion_rate"), (int, float))
    ]
    avg_rate = round(sum(active_rates) / len(active_rates), 2) if active_rates else None
    completed_count = sum(1 for r in active_rates if r >= 100.0)
    stagnation_alert_count = sum(
        1 for p in projects if len(p.get("stagnation_breakers_tripped") or []) > 0
    )
    def _safe_int(val: Any) -> int:
        try:
            return int(val)
        except (TypeError, ValueError):
            return 0

    cron_failed_count = sum(
        1
        for p in projects
        if _safe_int((p.get("ops_health") or {}).get("cron_failed")) > 0
    )

    missing_breakdown: dict[str, int] = {}
    for p in missing_projects:
        st = p["goal_status"]
        missing_breakdown[st] = missing_breakdown.get(st, 0) + 1

    tier_counts: dict[str, int] = {
        "sprint": 0,
        "cruise": 0,
        "autopilot": 0,
        "pending_goals": 0,
    }
    for p in projects:
        t = p.get("cadence_tier_display") or "pending_goals"
        tier_counts[t] = tier_counts.get(t, 0) + 1

    deliverables_total_count = sum(
        len(p.get("recent_deliverables") or []) for p in projects
    )
    projects_with_deliverables_count = sum(
        1 for p in projects if len(p.get("recent_deliverables") or []) > 0
    )
    generation_counts: dict[str, int] = {"v3": 0, "legacy": 0, "unknown": 0}
    for p in projects:
        g = p.get("main_control_generation") or "unknown"
        generation_counts[g] = generation_counts.get(g, 0) + 1
    projects_with_truth_board_count = sum(
        1 for p in projects if p.get("truth_board") is not None
    )

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)

    return {
        "schema_version": "1.0",
        "overview": {
            "generated_at": as_of_dt.isoformat(timespec="seconds"),
            "current_iso_week": week_info["iso_week"],
            "current_week_period": week_info["period"],
            "elapsed_week_ratio": week_info["elapsed_week_ratio"],
            "total_projects": len(projects),
            "active_goals_count": len(active_projects),
            "missing_goals_count": len(missing_projects),
            "missing_breakdown": missing_breakdown,
            "proactive_enabled_count": proactive_enabled_count,
            "proactive_paused_count": proactive_paused_count,
            "active_proactive_count": active_proactive_count,
            "average_completion_rate": avg_rate,
            "completed_projects_count": completed_count,
            "stagnation_alert_projects_count": stagnation_alert_count,
            "cron_failed_projects_count": cron_failed_count,
            "deliverables_total_count": deliverables_total_count,
            "projects_with_deliverables_count": projects_with_deliverables_count,
            "generation_counts": generation_counts,
            "projects_with_truth_board_count": projects_with_truth_board_count,
            "tier_counts": tier_counts,
        },
        "projects": projects,
        "meta": {
            "collector_ms": elapsed_ms,
            "proactive_config_path": (
                str(config.proactive_config_path)
                if config.proactive_config_path
                else ""
            ),
            "proactive_config_warning": proactive_warning,
            "deliverables_path": (
                str(config.deliverables_path)
                if config.deliverables_path
                else ""
            ),
            "deliverables_warning": deliverables_warning,
            "discovery_warnings": discovery_warnings,
            "zero_token_realtime": True,
        },
    }
