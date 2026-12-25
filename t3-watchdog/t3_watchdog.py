#!/usr/bin/env python3
"""
t3_watchdog.py — T3 Code 零轮询事件驱动中间服务区（异常自愈 + 多专线完结栅栏汇流汇报 CEO）

核心职责：
1. OS 级零轮询监听：通过 macOS `select.kqueue` (EVFILT_VNODE, O_EVTONLY) 监听 `statev2.sqlite-wal`
   及 `~/.t3/userdata` 目录变更；空闲时内核态阻塞休眠（0% CPU、0 磁盘轮询、0 LLM Token）。
2. 只读增量扫描：WAL 变更触发 500ms 去抖后，以 `mode=ro` 只读扫描 `orchestration_events`
   (`sequence > cursor`)，单次耗时 < 1ms，绝不向 `statev2.sqlite` 写入任何字节。
3. 三车道分级治理（Staging & Triage Hub）：
   - P0 急诊与瞬态自愈：识别 `STREAM_IDLE_TIMEOUT` 等瞬态断连，20s 冷却并二次确认仍处 `failed` 后，
     通过验签 Webhook 唤醒 T3 无状态秘书线程（`freshSession: true`）自动续跑 1 次；
     续跑成功不单独吵醒 CEO，随收口简报合并汇报；续跑仍挂、非瞬态错误（如地区/参数被拒）或
     5 分钟 ≥3 线程全局断网熔断时，秒级推送 macOS 系统弹窗 + 飞书私聊告警 + 上报对应项目 CEO。
   - P1 阶段收口微批汇流：仅针对主控 MCP 派发的业务执行容器（排除秘书自身、主控自身、定时任务与主人手敲互动），
     按项目开启 All-Settled 90s 静默栅栏（或 10min 防饿死上限），趁 CEO 空闲时打包为 1 条高密度
     《阶段收口汇流简报》排入 `🧠 <项目名>｜大衍3`（向下兼容 `⭐ <项目名>｜大衍` / `主控`）队列。
   - P2 静默台账：例行定时任务正常完结、人工对话轮次与已自愈事件静默记入 `~/.t3-watchdog/ledger/`。
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import select
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

CEO_TITLE_RE = re.compile(
    r"^(?:🧭\s*[^\s｜|][^\r\n]*?|(?:(?:🧠|⭐(?:\s*👑)?|👑)\s*)?[^\s🧭🧠⭐👑｜|][^｜|\r\n]*?)[｜|]\s*(?:大衍(?:\d+(?:\.\d+)?)?|主控)\s*$"
)
CEO_DAYAN_VER_RE = re.compile(r"[｜|]\s*大衍(\d*)(?:\.\d+)?\s*$")
TASK_ID_RE = re.compile(r"\b(T-\d{6}-\d{2}[A-Za-z0-9_-]*)\b")
TICKET_ID_RE = re.compile(r"外部工单号[：:]\s*(D-[A-Za-z0-9_-]+)")
WEEK_ID_RE = re.compile(r"^(?:(\d{4})-)?W(\d{1,2})$", re.IGNORECASE)

# 精确接力行匹配：仅匹配独立指令行或任务头标记，拒绝正文引用示例文本误触发
RELAY_STANDALONE_LINE_RE = re.compile(
    r"^(?:[*_`]*)(?:"
    r"\[\s*接力回执\s*[：:]\s*relay\s*\]"
    r"|(?:回调模式|接力回执)\s*[*_`]*\s*[：:]\s*[*_`'\"]?\s*relay\s*[*_`'\"]?"
    r")(?:[*_`]*)(?:\s*(?:[（(][^）)\n]{0,32}[）)]|[。；;,.])?\s*)?$",
    re.IGNORECASE,
)
RELAY_HEADER_LINE_RE = re.compile(
    r"^(?:"
    r"(?:[*_`]*(?:任务编号|Task)\s*[：:]\s*[*_`]*T-\d{6}-\d{2}[A-Za-z0-9_-]*[*_`]*\s+)"
    r"(?:\[\s*接力回执\s*[：:]\s*relay\s*\]|(?:回调模式|接力回执)\s*[*_`]*\s*[：:]\s*[*_`'\"]?relay[*_`'\"]?(?![A-Za-z0-9_]))"
    r"|\[\s*接力回执\s*[：:]\s*relay\s*\]\s*(?:[*_`]*(?:任务编号|Task)\s*[：:]|\S)"
    r")",
    re.IGNORECASE,
)
RELAY_META_EXCLUDE_RE = re.compile(
    r"(?:（如|\(如|例如|比如|示例|否则整行删除|不要写|严禁|禁止|未含|不含|不包含|显式包含|标记行|是否触发|测试)"
)

# 显式阻塞标识（行首/标题/列表项，排除文档示例引用）
EXPLICIT_BLOCKED_LINE_RE = re.compile(
    r"^(?:[#>*•\-\d.)\s_`*]*)"
    r"(?:"
    r"【\s*(?:阻塞上报|需主控介入)(?:[｜|:：\s][^】\n]{0,24})?\s*】"
    r"|\[\s*(?:BLOCKED_NEED_CEO|NEEDS_INFO)\s*\]"
    r")",
    re.IGNORECASE,
)
BLOCKED_META_EXCLUDE_RE = re.compile(
    r"(?:命中|例如|比如|示例|如\s*[【\[]|首行标注|标识[：:]|契约|测试|覆盖|正则)"
)
ADVISORY_SECTION_RE = re.compile(
    r"(?:风险提示|风险与注意|风险说明|注意事项|后续可选|可选建议|后续建议|下一步建议|可选方向|附[：:]\s*可选|避坑|参考建议|改进建议|优化建议|非阻塞提示|optional\s+next|next\s+steps)",
    re.IGNORECASE,
)
FULL_COMPLETION_OPENING_RE = re.compile(
    r"(?:已完成全部|已全部完成|已全线完工|已完工收口|已完成收口|已完成并(?:全部)?通过验收|已完成并验收全绿|已全部落地|已彻底闭环|已严格按序全部落盘|已完成\s*\*\*?T-\d+|任务\s*\*\*?[A-Za-z0-9_-]+\*\*?[^\n]{0,36}(?:已完成|已全部|已完工|已全线完工)|^(?:T-\d{6}-\d{2}[A-Za-z0-9_-]*)\s*(?:已完成|完成)\b)"
)
BLOCKED_LINE_NEGATION_RE = re.compile(
    r"(?:无需|不用|不需要|无阻塞|零阻塞|无\s*CAPTCHA|无CAPTCHA|未遇到|已解决|已排除|已绕过|已解除|已脱敏|可选|如果后续|未来如需|仅作为建议|历史自测|供参考|不阻塞|并非阻塞|没有阻塞|严禁|禁止向老板)"
)
SEMANTIC_HARD_STOP_RE = re.compile(
    r"(?:"
    r"(?:当前|目前|本任务|本轮|该步骤|执行|流程|推进|注册|发布|登录|构建).{0,16}(?:已阻塞|被阻塞|已卡死|卡住了|卡在|被迫暂停|被迫中断|无法继续(?:推进|执行)?|无法自行(?:完成|解决|推进))"
    r"|(?:无法继续(?:推进|执行)|暂时无法继续|卡死无法继续|缺少(?:关键|必要)(?:信息|凭据|权限|账号|参数)|缺关键信息|必须(?:先|等|由).{0,18}(?:提供|确认|拍板|扫码|授权|登录).{0,10}才能继续|需(?:要|先)?(?:您|老板|主人|主控|用户).{0,16}(?:提供|补充|确认|拍板|扫码|授权|输入|给).{0,14}(?:后才能继续|才能继续|方可继续|再继续))"
    r")",
    re.IGNORECASE,
)
SEMANTIC_CREDENTIAL_ASK_RE = re.compile(
    r"(?:请|需要|麻烦|亟需|等待|需由)(?:您|老板|主人|主控|用户)?(?:现在|先|手动|亲自|协助|帮忙|尽快)?(?:提供|补充|输入|发送|给出|完成|处理|协助)(?:一下)?[^。\n]{0,24}(?:凭据|密码|口令|账号|密钥|Token|API\s*Key|Access\s*Key|Cookie|验证码|短信验证码|接码|短信接码|扫码|二维码|二次验证|2FA|OTP|实名认证|KYC|手机号|授权码)",
    re.IGNORECASE,
)
SEMANTIC_HUMAN_GATE_RE = re.compile(
    r"(?:卡在|挡在|受阻于|遇到|触发|弹出|拦截于|强制要求)[^。\n]{0,22}(?:CAPTCHA|reCAPTCHA|hCaptcha|Turnstile|人机验证|滑块验证|扫码登录|微信扫码|短信验证码|短信接码|登录墙|二次验证|2FA|实名认证|KYC|手机号)",
    re.IGNORECASE,
)
SEMANTIC_HUMAN_GATE_STOP_SIGNAL_RE = re.compile(
    r"(?:无法继续|无法自动|无法绕过|无法跳过|已暂停|已停止|停在|请您|请老板|请主人|需要您|需要老板|需要人工|人工介入|手动完成|等待|断点|交接)"
)
SEMANTIC_DECISION_BLOCK_RE = re.compile(
    r"(?:"
    r"(?:请|需要|等待)(?:您|老板|主人|主控)(?:先)?(?:拍板|确认|回复|决定|授权|选择|提供)[^。\n]{0,30}(?:才能|后再|后继续|再继续|方可|以继续|，然后我|以便继续)"
    r"|(?:^|[#\s*•\-])(?:阻塞原因|卡点说明|需要老板提供|需要主人提供|待老板确认|待主人确认|需老板拍板|需主人拍板|需人工介入)[：:]"
    r")",
    re.IGNORECASE,
)

MD_LINK_RE = re.compile(r"(?<!!)\[([^\[\]\n]{1,120})\]\((https://[^\s)\]>\"'`]+)\)")
BARE_HTTPS_RE = re.compile(r"https://[^\s)\]>\"'`]+")

NOISE_URL_HOSTS = frozenset(
    {
        "localhost",
        "127.0.0.1",
        "0.0.0.0",
        "example.com",
        "www.example.com",
        "example.org",
        "example.net",
        "test.local",
        "relay.t3.codes",
        "img.shields.io",
        "shields.io",
        "badges.githubusercontent.com",
        "raw.githubusercontent.com",
        "avatars.githubusercontent.com",
        "user-images.githubusercontent.com",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "cdn.jsdelivr.net",
        "unpkg.com",
        "cdnjs.cloudflare.com",
        "www.w3.org",
        "w3.org",
        "schema.org",
        "json-schema.org",
        "purl.org",
    }
)
NOISE_URL_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".bmp",
    ".mp4",
    ".mov",
    ".mp3",
    ".wav",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".css",
    ".js",
    ".mjs",
    ".map",
)
GENERIC_LINK_LABELS = frozenset({"link", "url", "href", "here", "链接", "查看", "查看链接", "点击查看"})
MAX_DELIVERABLES_PER_PROJECT = 5

TRANSIENT_CODES = frozenset(
    {
        "STREAM_IDLE_TIMEOUT",
        "NETWORK_ERROR",
        "ECONNRESET",
        "ETIMEDOUT",
        "ENOTFOUND",
        "EAI_AGAIN",
        "CONNECTION_RESET",
        "UPSTREAM_TIMEOUT",
        "TRANSIENT_PROVIDER_ERROR",
    }
)

TRANSIENT_PATTERNS = (
    "timed out waiting for a response",
    "sent nothing for 15 minutes",
    "stream idle timeout",
    "network issue connecting",
    "retry this turn",
    "could not start this turn",
    "provider session failed to open",
    "failed to open antigravity provider session",
    "failed to open",
    "process exited with code",
    "stopped this turn because of an error",
)

FATAL_PATTERNS = (
    "user location is not supported",
    "invalid argument",
    "did not accept the model",
    "quota exceeded",
    "usage limit",
    "permission denied",
    "unauthorized",
    "unauthenticated",
)

DEFAULT_CONFIG: Dict[str, Any] = {
    "t3_userdata_dir": "~/.t3/userdata",
    "runtime_dir": "~/.t3-watchdog",
    "t3_registry_path": "~/.t3/project-main-controls.json",
    "proactive_controls_path": None,
    "deliverables_path": None,
    "debounce_ms": 500,
    "auto_retry_enabled": True,
    "retry_cooldown_seconds": 20,
    "max_auto_retries_per_incident": 1,
    "max_auto_retries_per_30m": 2,
    "no_auto_retry_project_ids": [],
    "no_auto_retry_thread_ids": [],
    "completion_staging_enabled": True,
    "relay_only_completion_wakeup": True,
    "blocked_escalation_enabled": True,
    "goal_propulsion_enabled": False,
    "goal_propulsion_settle_seconds": 30,
    "goal_propulsion_cooldown_seconds": 900,
    "goal_propulsion_daily_cap": 6,
    "goal_propulsion_consecutive_cap": 4,
    "goal_propulsion_max_no_progress_streak": 2,
    "goal_propulsion_breaker_cooldown_seconds": 21600,
    "no_goal_propulsion_project_ids": [],
    "all_settled_quiet_seconds": 90,
    "max_batch_wait_seconds": 600,
    "max_consecutive_ceo_relays": 3,
    "ceo_relay_window_seconds": 7200,
    "no_completion_staging_project_ids": [],
    "global_outage_window_seconds": 300,
    "global_outage_distinct_threads": 3,
    "global_outage_cooldown_seconds": 600,
    "offline_retry_ttl_auto_retry_seconds": 3600,
    "offline_retry_ttl_brief_seconds": 7200,
    "report_interrupted": False,
    "notify_macos_on_heal": True,
    "notify_macos_on_fatal": True,
    "notify_feishu_on_fatal": True,
    "feishu_user_open_id": "ou_b04e549945dc1d79910183ad1ba0a482",
    "lark_cli_bin": "/opt/homebrew/bin/lark-cli",
    "webhook_enabled": True,
    "dashboard_enabled": True,
    "dashboard_min_interval_seconds": 1.5,
}


def canonical_project_root(path: Optional[str]) -> Optional[str]:
    if not path or not str(path).strip():
        return None
    expanded = os.path.expanduser(str(path).strip())
    resolved = os.path.realpath(expanded)
    stripped = resolved.rstrip("/")
    return stripped or "/"


def has_explicit_relay_marker(text: Optional[str]) -> bool:
    """
    精确接力行匹配：仅识别派发消息中的独立指令行或结构化任务头标记
    （如独立行 `[接力回执：relay]` / `回调模式：relay` 或 `任务编号：T-xxx [接力回执：relay]`），
    自动忽略代码块、括号举例及正文文档说明，杜绝误触发。
    """
    if not text:
        return False
    in_code = False
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not s:
            continue
        # 去掉列表符与引用前缀
        line = re.sub(r"^[\s>*•\-]+", "", s).strip()
        if not line:
            continue
        if RELAY_META_EXCLUDE_RE.search(line):
            continue
        if RELAY_STANDALONE_LINE_RE.match(line):
            return True
        if RELAY_HEADER_LINE_RE.match(line):
            return True
    return False


def detect_blocked_reply(text: Optional[str]) -> Optional[Dict[str, str]]:
    """
    双层阻塞/缺信息检测器（零 Token，高精度低误报）：
    1. 显式标识层（行首/标题）：【阻塞上报】/【需主控介入】/【阻塞上报｜需主控介入】/[BLOCKED_NEED_CEO]/[NEEDS_INFO]
    2. 高置信语义层：排除代码块、表格行与「风险提示/后续可选建议/注意事项」段落后，
       精准识别卡死无法继续、要凭据/Token/账号/扫码/验证码/CAPTCHA、明确待确认后才能继续等硬阻塞。
    """
    if not text or not text.strip():
        return None

    # 剥离代码块
    non_code_lines: List[str] = []
    in_code = False
    for raw in text.splitlines():
        st = raw.strip()
        if st.startswith("```"):
            in_code = not in_code
            continue
        if not in_code:
            non_code_lines.append(raw)

    # Layer 1: 显式阻塞标识（行首/标题，不受普通完工句式抑制）
    for raw in non_code_lines:
        s = raw.strip()
        if not s:
            continue
        if BLOCKED_META_EXCLUDE_RE.search(s):
            continue
        m = EXPLICIT_BLOCKED_LINE_RE.match(s)
        if m:
            excerpt = extract_deliverable_summary("\n".join(non_code_lines), max_chars=240)
            return {
                "source": "explicit_marker",
                "tag": m.group(0).strip(),
                "excerpt": excerpt,
            }

    # Layer 2: 按章节过滤掉「风险提示 / 后续可选建议 / 注意事项」等非阻塞建议段及 Markdown 表格行
    filtered_lines: List[str] = []
    in_advisory_section = False
    for raw in non_code_lines:
        s = raw.strip()
        if not s:
            filtered_lines.append("")
            continue
        is_heading = bool(re.match(r"^#{1,6}\s+", s) or re.match(r"^\*\*[^*\n]{2,36}\*\*[：:]?\s*$", s))
        if is_heading:
            in_advisory_section = bool(ADVISORY_SECTION_RE.search(s))
            if not in_advisory_section:
                filtered_lines.append(s)
            continue
        if in_advisory_section:
            continue
        # 过滤 Markdown 表格行，防止周报指标表（如「唯一硬阻塞为主理人...」）误触发
        if s.startswith("|") and s.endswith("|"):
            continue
        # 过滤单行以「风险提示：/后续可选建议：」开头的非阻塞附注
        if re.match(r"^(?:[-*•>]\s*)?(?:\*\*)?(?:风险提示|注意事项|后续可选建议|可选建议|后续建议|避坑提醒|供参考)(?:\*\*)?[：:]", s):
            continue
        filtered_lines.append(s)

    prose_lines = [ln for ln in filtered_lines if ln]
    if not prose_lines:
        return None

    opening = " ".join(prose_lines[:2])
    looks_fully_completed = bool(FULL_COMPLETION_OPENING_RE.search(opening))
    full_filtered = "\n".join(prose_lines)

    for ln in prose_lines:
        if BLOCKED_LINE_NEGATION_RE.search(ln):
            continue
        # 2A. 明确硬卡死 / 无法继续推进 / 必须等待输入后才能继续
        m_hard = SEMANTIC_HARD_STOP_RE.search(ln)
        if m_hard:
            # 若开头已宣布全线完工，仅当明确说「无法继续/才能继续/已卡死/缺关键信息」才穿透
            if not looks_fully_completed or re.search(r"(?:无法继续|才能继续|已卡死|缺(?:少)?(?:关键|必要))", m_hard.group(0)):
                return {
                    "source": "semantic_blocked",
                    "tag": "硬阻塞/无法继续",
                    "excerpt": clean_digest(ln, max_chars=220),
                }
        # 2B. 明确索要凭据/密码/Token/验证码/扫码/KYC
        m_cred = SEMANTIC_CREDENTIAL_ASK_RE.search(ln)
        if m_cred:
            if not looks_fully_completed or re.search(r"(?:才能继续|后继续|亟需|等待|请(?:您|老板|主人)(?:现在|先|尽快))", ln):
                return {
                    "source": "semantic_blocked",
                    "tag": "需凭据/人工验证",
                    "excerpt": clean_digest(ln, max_chars=220),
                }
        # 2C. 遇到 CAPTCHA / 人机验证 / 扫码登录 / 短信验证码 + 明确停顿/人工介入信号
        if SEMANTIC_HUMAN_GATE_RE.search(ln) and SEMANTIC_HUMAN_GATE_STOP_SIGNAL_RE.search(full_filtered):
            return {
                "source": "semantic_blocked",
                "tag": "人机验证/登录闸门",
                "excerpt": clean_digest(ln, max_chars=220),
            }
        # 2D. 未全线完工时，明确请求老板/主控拍板或确认后才能继续
        if not looks_fully_completed and SEMANTIC_DECISION_BLOCK_RE.search(ln):
            return {
                "source": "semantic_blocked",
                "tag": "待确认/缺关键信息",
                "excerpt": clean_digest(ln, max_chars=220),
            }

    return None


def _parse_week_id(raw: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    if not raw:
        return None, None
    m = WEEK_ID_RE.match(str(raw).strip())
    if not m:
        return None, None
    return (int(m.group(1)) if m.group(1) else None), int(m.group(2))


def _compute_objective_rate(obj: Dict[str, Any]) -> float:
    if isinstance(obj.get("completion_rate"), (int, float)):
        return max(0.0, min(100.0, float(obj["completion_rate"])))
    krs = obj.get("key_results")
    if isinstance(krs, list) and krs:
        w_sum = 0.0
        weighted = 0.0
        for kr in krs:
            if not isinstance(kr, dict):
                continue
            kw = float(kr.get("weight") or 0.0)
            kr_rate = _compute_objective_rate(kr)
            w_sum += kw
            weighted += kw * kr_rate
        if w_sum > 0:
            return max(0.0, min(100.0, weighted / w_sum))
    target = obj.get("target")
    current = obj.get("current")
    baseline = obj.get("baseline", 0.0)
    if isinstance(target, (int, float)) and isinstance(current, (int, float)):
        t_val = float(target)
        c_val = float(current)
        b_val = float(baseline) if isinstance(baseline, (int, float)) else 0.0
        if t_val == b_val:
            return 100.0 if c_val >= t_val else 0.0
        ratio = (c_val - b_val) / (t_val - b_val)
        return max(0.0, min(100.0, ratio * 100.0))
    return 0.0


def inspect_weekly_goal_state(workspace_root: Optional[str], now_ts: float) -> Dict[str, Any]:
    """
    零 Token 读取 <project_root>/ops/ceo/weekly-state.json，判定：
    1. 是否属于当前自然周且已确认有效目标（goals/objectives 非空）；
    2. 加权总完成率是否 < 100%；
    3. 提取未达标目标清单供自推进续力参考。
    """
    canon = canonical_project_root(workspace_root)
    if not canon:
        return {"eligible": False, "reason": "no_workspace_root"}
    state_file = Path(canon) / "ops" / "ceo" / "weekly-state.json"
    if not state_file.is_file():
        return {"eligible": False, "reason": "missing_weekly_state"}
    try:
        doc = json.loads(state_file.read_text(encoding="utf-8"))
    except Exception:
        return {"eligible": False, "reason": "invalid_weekly_state_json"}
    if not isinstance(doc, dict):
        return {"eligible": False, "reason": "invalid_weekly_state_root"}

    if doc.get("goals_confirmed") is False:
        return {"eligible": False, "reason": "unconfirmed_goals"}
    goal_status = str(doc.get("goal_status") or (doc.get("summary") or {}).get("goal_status") or "").strip()
    if goal_status in ("missing_state_file", "empty_goals", "stale_week", "unconfirmed_goals", "pending_confirmation"):
        return {"eligible": False, "reason": f"goal_status_{goal_status}"}

    objectives = doc.get("objectives")
    if objectives is None:
        objectives = doc.get("goals")
    if not isinstance(objectives, list) or len(objectives) == 0:
        return {"eligible": False, "reason": "empty_goals"}

    now_local = dt.datetime.fromtimestamp(now_ts).astimezone()
    as_of_date = now_local.date()
    iso_year, iso_week, _ = as_of_date.isocalendar()
    current_iso_week = f"{iso_year}-W{iso_week:02d}"

    state_week_id = str(doc.get("week_id") or "").strip()
    sy, sw = _parse_week_id(state_week_id)
    if not state_week_id or sw is None:
        return {"eligible": False, "reason": "missing_week_id"}
    if sy is not None and (sy, sw) != (iso_year, iso_week):
        return {"eligible": False, "reason": f"week_mismatch:{state_week_id}!={current_iso_week}"}
    if sy is None and sw != iso_week:
        return {"eligible": False, "reason": f"week_mismatch:{state_week_id}!={current_iso_week}"}

    end_str = str(doc.get("end_date") or "").strip()
    if end_str:
        try:
            if as_of_date > dt.date.fromisoformat(end_str):
                return {"eligible": False, "reason": f"past_end_date:{end_str}"}
        except ValueError:
            pass
    start_str = str(doc.get("start_date") or "").strip()
    if start_str:
        try:
            if as_of_date < dt.date.fromisoformat(start_str):
                return {"eligible": False, "reason": f"before_start_date:{start_str}"}
        except ValueError:
            pass

    summary = doc.get("summary") if isinstance(doc.get("summary"), dict) else {}
    raw_rate = summary.get("weighted_completion_rate")
    if isinstance(raw_rate, (int, float)):
        weighted_rate = float(raw_rate)
    else:
        w_sum = 0.0
        weighted = 0.0
        for obj in objectives:
            if not isinstance(obj, dict):
                continue
            w = float(obj.get("weight") or 0.0)
            r = _compute_objective_rate(obj)
            w_sum += w
            weighted += w * r
        if w_sum > 0:
            weighted_rate = weighted / w_sum
        else:
            rates = [_compute_objective_rate(o) for o in objectives if isinstance(o, dict)]
            weighted_rate = sum(rates) / len(rates) if rates else 0.0

    weighted_rate = round(max(0.0, weighted_rate), 2)
    if weighted_rate >= 99.999:
        return {"eligible": False, "reason": "goal_completed_100pct", "week_id": state_week_id, "rate": weighted_rate}

    unfinished: List[Dict[str, Any]] = []
    for obj in objectives:
        if not isinstance(obj, dict):
            continue
        r = round(_compute_objective_rate(obj), 1)
        if r < 99.95:
            unfinished.append(
                {
                    "id": str(obj.get("id") or ""),
                    "title": str(obj.get("title") or obj.get("name") or "未命名目标")[:60],
                    "rate": r,
                    "weight": float(obj.get("weight") or 0.0),
                }
            )
    unfinished.sort(key=lambda x: (-x["weight"], x["rate"]))
    stagnation_tripped = summary.get("stagnation_breakers_tripped") or []
    return {
        "eligible": True,
        "week_id": state_week_id,
        "rate": weighted_rate,
        "unfinished_goals": unfinished[:3],
        "stagnation_tripped_count": len(stagnation_tripped) if isinstance(stagnation_tripped, list) else 0,
    }


def format_iso_local(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def extract_deliverable_summary(text: Optional[str], max_chars: int = 140) -> str:
    if not text or not text.strip():
        return "（已完成本轮交付）"
    para_lines: List[str] = []
    in_code = False
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("```"):
            in_code = not in_code
            if para_lines:
                break
            continue
        if in_code:
            continue
        if not s:
            if para_lines and sum(len(x) for x in para_lines) >= 18:
                break
            continue
        if s in ("---", "***", "___") or s.startswith("|"):
            if para_lines:
                break
            continue
        cleaned = re.sub(r"^#{1,6}\s*", "", s)
        cleaned = re.sub(r"^[-*•]\s+", "", cleaned)
        cleaned = re.sub(r"^\d+[.)、]\s+", "", cleaned)
        cleaned = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", cleaned)
        cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
        cleaned = re.sub(r"https?://\S+", "", cleaned)
        cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
        cleaned = cleaned.replace("**", "").replace("`", "")
        cleaned = re.sub(r"\s+", " ", cleaned)
        cleaned = re.sub(r"\s+([。，；：！？,.])", r"\1", cleaned).strip(" -—:：|")
        if not cleaned:
            continue
        para_lines.append(cleaned)
        if sum(len(x) for x in para_lines) >= max_chars + 20:
            break
    joined = " · ".join(para_lines) if len(para_lines) > 1 else (para_lines[0] if para_lines else "")
    joined = re.sub(r"\s+", " ", joined).strip()
    if not joined:
        return clean_digest(text, max_chars=max_chars)
    if len(joined) > max_chars:
        return joined[: max_chars - 1].rstrip() + "…"
    return joined


def _clean_candidate_url(raw_url: str) -> Optional[str]:
    url = raw_url.strip().rstrip(".,;:!?\"']}>。，；：！？）》】")
    while url.endswith(")") and url.count("(") < url.count(")"):
        url = url[:-1]
    if not url.startswith("https://"):
        return None
    if any(ch in url for ch in ("<", ">", "{", "}", "…", " ", "\t", "\n")):
        return None
    if "..." in url or "your-domain" in url.lower() or "placeholder" in url.lower():
        return None
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if not host or "." not in host or host in NOISE_URL_HOSTS:
        return None
    if host.endswith(".local") or host.endswith(".internal") or host.endswith(".example"):
        return None
    path_low = (parsed.path or "").lower()
    if any(path_low.endswith(ext) for ext in NOISE_URL_EXTENSIONS):
        return None
    return url


def _derive_link_label(url: str, raw_label: Optional[str]) -> str:
    if raw_label:
        lbl = re.sub(r"\*\*([^*]+)\*\*", r"\1", raw_label)
        lbl = lbl.replace("**", "").replace("`", "")
        lbl = re.sub(r"\s+", " ", lbl).strip()
        if lbl and not lbl.lower().startswith(("http://", "https://")) and lbl.lower() not in GENERIC_LINK_LABELS:
            return lbl if len(lbl) <= 40 else (lbl[:39].rstrip() + "…")

    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    parts = [p for p in (parsed.path or "").split("/") if p]
    if host.endswith("feishu.cn") or host.endswith("larkoffice.com"):
        if "docx" in parts or "docs" in parts:
            return "飞书文档"
        if "wiki" in parts:
            return "飞书知识库"
        if "sheets" in parts:
            return "飞书表格"
        if "base" in parts:
            return "飞书多维表格"
        if "slides" in parts:
            return "飞书幻灯片"
        if "drive" in parts:
            return "飞书云盘"
        return "飞书链接"
    if host == "github.com" and len(parts) >= 2:
        repo = parts[1]
        if len(parts) >= 4 and parts[2] == "pull" and parts[3].isdigit():
            return f"PR #{parts[3]} ({repo})"[:40]
        if len(parts) >= 4 and parts[2] == "issues" and parts[3].isdigit():
            return f"Issue #{parts[3]} ({repo})"[:40]
        if len(parts) >= 4 and parts[2] == "discussions" and parts[3].isdigit():
            return f"Discussion #{parts[3]} ({repo})"[:40]
        if len(parts) >= 3 and parts[2] == "releases":
            return f"Release ({repo})"[:40]
        return f"GitHub ({repo})"[:40]
    short = host + ("/" + "/".join(parts[:2]) if parts else "")
    return short if len(short) <= 40 else (short[:39].rstrip() + "…")


def extract_deliverable_links(text: Optional[str], max_links: int = 6) -> List[Dict[str, str]]:
    if not text or "https://" not in text:
        return []
    candidates: List[Tuple[int, str, Optional[str]]] = []
    md_spans: List[Tuple[int, int]] = []
    for m in MD_LINK_RE.finditer(text):
        md_spans.append((m.start(), m.end()))
        candidates.append((m.start(), m.group(2), m.group(1)))

    for m in BARE_HTTPS_RE.finditer(text):
        pos = m.start()
        if any(s <= pos < e for s, e in md_spans):
            continue
        # 跳过 Markdown 图片 ![alt](https://...)
        if pos >= 2 and text[pos - 2 : pos] == "](" and "!" in text[max(0, pos - 120) : pos]:
            prefix = text[max(0, pos - 120) : pos]
            if re.search(r"!\[[^\[\]\n]*\]\($", prefix):
                continue
        candidates.append((pos, m.group(0), None))

    candidates.sort(key=lambda item: item[0])
    seen: set = set()
    results: List[Dict[str, str]] = []
    for _, raw_url, raw_label in candidates:
        cleaned = _clean_candidate_url(raw_url)
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        results.append({"label": _derive_link_label(cleaned, raw_label), "url": cleaned})
        if len(results) >= max_links:
            break
    return results


def is_ceo_title(title: Optional[str]) -> bool:
    if not title:
        return False
    s = str(title).strip()
    if not s or "全局异常与回执收发秘书" in s:
        return False
    return bool(CEO_TITLE_RE.match(s))


def ceo_title_rank(title: Optional[str]) -> int:
    """
    为主控标题计算世代优先级（越高越优先，非主控返回 0）：
    - 5: 新版 v3.0 `🧠 <项目名>｜大衍3`（及 `🧠 ...｜大衍<n>=3+`）
    - 4: `🧠 <项目名>｜大衍` 或带版本后缀 `｜大衍3+`（无 🧠 前缀）
    - 3: 历史 v2 `⭐ <项目名>｜大衍` / 通用 `｜大衍`
    - 2: 历史升级皇冠 `⭐👑 <项目名>｜主控`
    - 1: 历史基础 `⭐ <项目名>｜主控` / 通用 `｜主控`
    """
    if not is_ceo_title(title):
        return 0
    s = str(title).strip()
    if s.startswith("🧭"):
        return 6
    has_brain = s.startswith("🧠")
    m = CEO_DAYAN_VER_RE.search(s)
    if m:
        ver_str = m.group(1)
        ver_num = int(ver_str) if ver_str.isdigit() else 0
        if has_brain and ver_num >= 3:
            return 5
        if has_brain or ver_num >= 3:
            return 4
        return 3
    if "👑" in s:
        return 2
    return 1


def parse_iso_ts(ts: Optional[str]) -> Optional[float]:
    if not ts:
        return None
    try:
        s = ts.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return dt.datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def format_duration(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "未知时长"
    sec = int(round(seconds))
    if sec < 60:
        return f"{sec}秒"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"{mins}分{rem:02d}秒"
    hrs, mins = divmod(mins, 60)
    return f"{hrs}小时{mins:02d}分"


def clean_digest(text: Optional[str], max_chars: int = 260) -> str:
    if not text:
        return "（本轮无文本摘要输出）"
    lines = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s == "---":
            continue
        s = re.sub(r"^#{1,6}\s*", "", s)
        lines.append(s)
        if sum(len(x) for x in lines) >= max_chars + 40:
            break
    joined = " / ".join(lines)
    joined = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", joined)
    joined = re.sub(r"\*\*([^*]+)\*\*", r"\1", joined)
    joined = joined.replace("**", "").replace("`", "")
    joined = re.sub(r"\s+", " ", joined).strip()
    if len(joined) > max_chars:
        return joined[: max_chars - 1].rstrip() + "…"
    return joined or "（本轮无文本摘要输出）"


def classify_error_item(run_status: str, error_item_payload: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    将异常终态严格划分为：
    - ignore: 已自愈（Provider recovered）或非开启的手动打断
    - transient: 瞬态可重试（STREAM_IDLE_TIMEOUT / 15m 静默 / 启动握手抖动 / 异常退出）
    - fatal: 明确不可重试或未知高风险错误（retryable=False / 地域限制 / 参数模型非法）
    - interrupted: 无 error item 的手动/系统中断
    """
    if not error_item_payload:
        if run_status == "interrupted":
            return {
                "category": "interrupted",
                "code": "INTERRUPTED",
                "failure_class": "interrupted",
                "retryable_flag": False,
                "title": "Interrupted",
                "message": "Run was interrupted without provider error item.",
                "diagnosis": "会话被手动中断或服务重启打断",
            }
        return {
            "category": "fatal",
            "code": "UNKNOWN_FAILURE",
            "failure_class": "unknown",
            "retryable_flag": None,
            "title": "Run failed",
            "message": "Run entered failed state without error turn item.",
            "diagnosis": "未捕获具体错误项，建议人工核查上下文后再决定是否重试",
        }

    item_status = error_item_payload.get("status")
    title = str(error_item_payload.get("title") or "Provider error")
    if item_status == "completed" or title == "Provider recovered":
        return {
            "category": "ignore",
            "code": "RECOVERED",
            "failure_class": "recovered",
            "retryable_flag": True,
            "title": title,
            "message": "Provider recovered automatically.",
            "diagnosis": "Provider 已内部自愈",
        }

    failure = error_item_payload.get("failure") or {}
    f_class = str(failure.get("class") or "provider_error")
    code = str(failure.get("code") or "")
    retryable_flag = failure.get("retryable")
    msg = str(
        failure.get("message")
        or error_item_payload.get("message")
        or error_item_payload.get("detail")
        or title
    ).strip()
    lower_msg = msg.lower()
    lower_title = title.lower()

    # 1. 明确不可自动重试错误（地域限制、模型/参数非法、配额耗尽、鉴权失败）优先判 fatal
    if f_class == "usage_limit" or any(p in lower_msg for p in FATAL_PATTERNS):
        if "location is not supported" in lower_msg:
            diag = "代理/网络出口地区不受上游 API 支持（重试必败，请切换合规代理节点）"
        elif "did not accept the model" in lower_msg or "invalid argument" in lower_msg:
            diag = "模型或请求参数不被接受（需调整模型或输入后重试）"
        elif f_class == "usage_limit" or "quota" in lower_msg:
            diag = "触发额度或速率限制（请等待配额恢复或切换模型）"
        else:
            diag = "上游标记为不可自动重试错误，需人工介入排查"
        return {
            "category": "fatal",
            "code": code or "NON_RETRYABLE",
            "failure_class": f_class,
            "retryable_flag": False,
            "title": title,
            "message": msg,
            "diagnosis": diag,
        }

    # 2. 传输层/网络断连/15m 静默/冷启动握手失败（即使 provider 侧标记 retryable=false 仍可由上层受控续跑 1 次）
    if (
        code in TRANSIENT_CODES
        or f_class == "transport_error"
        or any(p in lower_msg for p in TRANSIENT_PATTERNS)
        or "session failed to open" in lower_title
    ):
        if code == "STREAM_IDLE_TIMEOUT" or "timed out" in lower_msg or "15 minutes" in lower_msg:
            diag = "长轮次上游 SSE 断流满 15 分钟触发 T3 保护断开（瞬态超时，适合自动续跑）"
        elif code == "NETWORK_ERROR" or f_class == "transport_error" or "network issue" in lower_msg:
            diag = "上游网络连接瞬态中断（transport_error/NETWORK_ERROR，允许冷却后受控单次续跑）"
        elif "session failed to open" in lower_title or "could not start this turn" in lower_msg:
            diag = "Provider 会话握手/冷启动瞬态失败（适合冷却后重试 1 次）"
        else:
            diag = "Provider 运行期瞬态中断（允许受控单次续跑）"
        return {
            "category": "transient",
            "code": code or "TRANSIENT_PROVIDER_ERROR",
            "failure_class": f_class,
            "retryable_flag": True,
            "title": title,
            "message": msg,
            "diagnosis": diag,
        }

    if retryable_flag is False:
        return {
            "category": "fatal",
            "code": code or "NON_RETRYABLE",
            "failure_class": f_class,
            "retryable_flag": False,
            "title": title,
            "message": msg,
            "diagnosis": "上游标记为不可自动重试错误，需人工介入排查",
        }

    if retryable_flag is True:
        return {
            "category": "transient",
            "code": code or "TRANSIENT_PROVIDER_ERROR",
            "failure_class": f_class,
            "retryable_flag": True,
            "title": title,
            "message": msg,
            "diagnosis": "Provider 标记为可重试错误（允许受控单次续跑）",
        }

    return {
        "category": "fatal",
        "code": code or "UNCLASSIFIED_ERROR",
        "failure_class": f_class,
        "retryable_flag": retryable_flag,
        "title": title,
        "message": msg,
        "diagnosis": "未命中瞬态白名单，为防副作用仅上报不自动重跑",
    }


class Notifier:
    """负责本地通知、飞书告警与 T3 Webhook 投递（支持测试注入 mock）。"""

    def __init__(self, config: Dict[str, Any], runtime_dir: Path, logger: logging.Logger):
        self.config = config
        self.runtime_dir = runtime_dir
        self.logger = logger

    def load_webhook_credentials(self) -> Optional[Tuple[str, str, Optional[str]]]:
        wh_path = self.runtime_dir / "webhook.json"
        sec_path = self.runtime_dir / "hmac.secret"
        if not wh_path.is_file() or not sec_path.is_file():
            return None
        try:
            wh = json.loads(wh_path.read_text(encoding="utf-8"))
            secret = sec_path.read_text(encoding="utf-8").strip()
            url = wh.get("webhookUrl")
            hub_tid = wh.get("hubThreadId")
            if not url or not secret:
                return None
            return str(url), secret, (str(hub_tid) if hub_tid else None)
        except Exception as exc:
            self.logger.error("读取 webhook 凭证失败: %s", exc)
            return None

    def send_macos(self, title: str, subtitle: str, message: str, sound: bool = False) -> bool:
        try:
            def esc(s: str) -> str:
                return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:220]

            script = f'display notification "{esc(message)}" with title "{esc(title)}" subtitle "{esc(subtitle)}"'
            if sound:
                script += ' sound name "Ping"'
            subprocess.run(
                ["/usr/bin/osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            return True
        except Exception as exc:
            self.logger.warning("macOS 通知发送异常: %s", exc)
            return False

    def send_feishu(self, markdown_text: str, idempotency_key: str) -> bool:
        lark_bin = str(self.config.get("lark_cli_bin") or "/opt/homebrew/bin/lark-cli")
        open_id = str(self.config.get("feishu_user_open_id") or "").strip()
        if not open_id or not os.path.isfile(lark_bin):
            return False
        idem = re.sub(r"[^A-Za-z0-9_.:-]", "-", idempotency_key)[:48]
        try:
            proc = subprocess.run(
                [
                    lark_bin,
                    "im",
                    "+messages-send",
                    "--as",
                    "bot",
                    "--user-id",
                    open_id,
                    "--markdown",
                    markdown_text,
                    "--idempotency-key",
                    idem,
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode != 0:
                self.logger.warning("飞书推送失败 rc=%s: %s", proc.returncode, proc.stderr[:240])
                return False
            return True
        except Exception as exc:
            self.logger.warning("飞书推送异常: %s", exc)
            return False

    def post_webhook(self, action: str, batch_id: str, coalesce_key: str, payload_obj: Dict[str, Any]) -> Tuple[bool, str]:
        if not self.config.get("webhook_enabled", True):
            return False, "webhook_disabled"
        creds = self.load_webhook_credentials()
        if not creds:
            return False, "missing_webhook_credentials"
        url, secret, _ = creds
        envelope = {
            "action": action,
            "batch_id": batch_id,
            "coalesce_key": coalesce_key,
            "payload_json": json.dumps(payload_obj, ensure_ascii=False),
        }
        raw = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        req = urllib.request.Request(
            url,
            data=raw,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "t3-watchdog/1.1",
                "Connection": "close",
                "x-t3-watchdog-sig": sig,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = resp.read().decode("utf-8", errors="replace")[:200]
                if 200 <= resp.status < 300:
                    return True, body
                return False, f"http_{resp.status}:{body}"
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8", errors="replace")[:200]
            return False, f"http_{err.code}:{body}"
        except Exception as exc:
            return False, f"network_error:{exc}"


class T3WatchdogEngine:
    """中间服务区核心状态机（纯只读访问 statev2.sqlite，本地状态独立落盘 ~/.t3-watchdog/）。"""

    def __init__(
        self,
        config: Dict[str, Any],
        notifier: Optional[Notifier] = None,
        now_fn: Callable[[], float] = time.time,
        logger: Optional[logging.Logger] = None,
    ):
        self.config = {**DEFAULT_CONFIG, **config}
        self.userdata_dir = Path(os.path.expanduser(self.config["t3_userdata_dir"]))
        self.db_path = self.userdata_dir / "statev2.sqlite"
        self.wal_path = self.userdata_dir / "statev2.sqlite-wal"
        self.env_id_path = self.userdata_dir / "environment-id"
        self.runtime_dir = Path(os.path.expanduser(self.config["runtime_dir"]))
        self.state_path = self.runtime_dir / "state.json"
        self.ledger_dir = self.runtime_dir / "ledger"
        self.registry_path = Path(os.path.expanduser(self.config["t3_registry_path"]))
        raw_proactive = (
            self.config.get("proactive_controls_path")
            or os.environ.get("MAIN_CONTROL_PROACTIVE_CONFIG")
            or "~/.t3/project-proactive-controls.json"
        )
        self.proactive_controls_path = Path(os.path.expanduser(str(raw_proactive)))
        raw_deliverables = (
            self.config.get("deliverables_path")
            or os.environ.get("MAIN_CONTROL_DELIVERABLES_PATH")
            or "~/.t3/recent-deliverables.json"
        )
        self.deliverables_path = Path(os.path.expanduser(str(raw_deliverables)))
        self.now_fn = now_fn
        self.logger = logger or logging.getLogger("t3-watchdog")

        self.runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.ledger_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        self.notifier = notifier or Notifier(self.config, self.runtime_dir, self.logger)
        self.environment_id = self._read_environment_id()
        self.hub_thread_id = self._discover_hub_thread_id()
        self.state = self._load_state()
        self.template_path = Path(__file__).resolve().parent / "dashboard_template.html"
        self.last_dashboard_export_at = 0.0
        self.last_html_bake_at = 0.0

    def _read_environment_id(self) -> str:
        try:
            if self.env_id_path.is_file():
                return self.env_id_path.read_text(encoding="utf-8").strip()
        except Exception:
            pass
        return "local"

    def _discover_hub_thread_id(self) -> Optional[str]:
        if self.config.get("hub_thread_id"):
            return str(self.config["hub_thread_id"])
        creds = self.notifier.load_webhook_credentials()
        if creds and creds[2]:
            return creds[2]
        return None

    @contextlib.contextmanager
    def _connect_ro(self):
        uri = f"file:{self.db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _load_state(self) -> Dict[str, Any]:
        default_state: Dict[str, Any] = {
            "version": 1,
            "last_sequence": None,
            "processed_runs": {},          # "{run_id}:{status}" -> epoch
            "processed_blocked_events": {},# dedupe_key -> epoch (runtime_request / waitingForInput / blocked)
            "thread_retry_state": {},      # thread_id -> {consecutive_failures, retry_timestamps, pending_heal_note}
            "pending_retries": {},         # thread_id -> {due_at, run_id, ordinal, project_id, ...}
            "project_buckets": {},         # project_id -> {first_at, last_at, ceo_thread_id, project_title, items: [], failures: []}
            "project_relays": {},          # project_id -> {count, window_started_at}
            "pending_propulsion": {},      # project_id -> {due_at, project_title, workspace_root, ceo_thread_id, ...}
            "project_propulsion": {},      # project_id -> {last_propulsion_at, daily_date, daily_count, consecutive_count, no_progress_streak, last_rate, last_link_urls, breaker_tripped_until}
            "recent_failures": [],         # [{ts, thread_id, project_title, thread_title, code, message}]
            "global_outage_until": 0.0,
            "last_global_alert_at": 0.0,
            "webhook_retry_queue": [],     # [{due_at, attempts, expires_at, action, batch_id, coalesce_key, payload}]
            "stats": {
                "events_scanned": 0,
                "auto_retries_sent": 0,
                "fatal_alerts_sent": 0,
                "blocked_escalations_sent": 0,
                "goal_propulsions_sent": 0,
                "propulsion_breakers_tripped": 0,
                "ceo_briefs_sent": 0,
                "global_outages_tripped": 0,
                "silent_completions_recorded": 0,
                "proactive_suppressed_relays": 0,
            },
        }
        if self.state_path.is_file():
            try:
                loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for k, v in default_state.items():
                        loaded.setdefault(k, v)
                    if isinstance(loaded.get("stats"), dict):
                        for sk, sv in default_state["stats"].items():
                            loaded["stats"].setdefault(sk, sv)
                    return loaded
            except Exception as exc:
                self.logger.warning("状态文件损坏，将重建: %s", exc)
        return default_state

    def save_state(self) -> None:
        self._prune_state()
        tmp = self.state_path.with_suffix(f".tmp.{os.getpid()}")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.state_path)

    def _prune_state(self) -> None:
        now = self.now_fn()
        pr = self.state["processed_runs"]
        if len(pr) > 2000:
            items = sorted(pr.items(), key=lambda kv: kv[1], reverse=True)[:1200]
            self.state["processed_runs"] = dict(items)
        pb = self.state.get("processed_blocked_events") or {}
        if len(pb) > 1000:
            items = sorted(pb.items(), key=lambda kv: kv[1], reverse=True)[:600]
            self.state["processed_blocked_events"] = dict(items)
        win = float(self.config["global_outage_window_seconds"])
        self.state["recent_failures"] = [
            x for x in self.state["recent_failures"] if now - float(x.get("ts", 0)) <= max(win * 2, 900)
        ]

    def append_ledger(self, record: Dict[str, Any]) -> None:
        day = dt.datetime.fromtimestamp(self.now_fn()).strftime("%Y-%m-%d")
        path = self.ledger_dir / f"{day}.ndjson"
        record_out = {"logged_at": dt.datetime.fromtimestamp(self.now_fn()).isoformat(), **record}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record_out, ensure_ascii=False) + "\n")

    def thread_link(self, title: str, thread_id: str) -> str:
        clean_title = (title or thread_id).replace("[", "（").replace("]", "）")
        return f"[{clean_title}](t3-thread://v2/{self.environment_id}/{thread_id})"

    def thread_url(self, thread_id: str) -> str:
        return f"t3-thread://v2/{self.environment_id}/{thread_id}"

    def is_project_proactive_enabled(self, workspace_root: Optional[str]) -> bool:
        """读取 ~/.t3/project-proactive-controls.json（优先读项目显式开关，其次读顶层 default_proactive_enabled，缺失文件时向后兼容默认 True）。"""
        canon = canonical_project_root(workspace_root)
        if not canon or not self.proactive_controls_path.is_file():
            return True
        try:
            data = json.loads(self.proactive_controls_path.read_text(encoding="utf-8"))
        except Exception as exc:
            self.logger.warning("读取主动推进控制文件失败（按默认降级）: %s", exc)
            return True
        if not isinstance(data, dict):
            return True
        default_val = data.get("default_proactive_enabled")
        fallback = default_val if isinstance(default_val, bool) else True
        projects = data.get("projects")
        if not isinstance(projects, dict):
            return fallback
        for raw_key, entry in projects.items():
            if not isinstance(entry, dict):
                continue
            if canonical_project_root(str(raw_key)) == canon:
                val = entry.get("proactive_enabled")
                if isinstance(val, bool):
                    return val
                return fallback
        return fallback

    def _record_recent_deliverable(
        self,
        workspace_root: Optional[str],
        thread_id: str,
        thread_title: str,
        task_id: str,
        raw_assistant_text: Optional[str],
        completed_ts: float,
    ) -> bool:
        """零 Token 提取执行容器最终回复摘要与真实 https:// 链接，原子写入 ~/.t3/recent-deliverables.json。"""
        canon = canonical_project_root(workspace_root)
        if not canon:
            return False
        links = extract_deliverable_links(raw_assistant_text)
        has_text = bool(raw_assistant_text and raw_assistant_text.strip())
        if not has_text and not links:
            return False

        summary = extract_deliverable_summary(raw_assistant_text, max_chars=140)
        completed_iso = format_iso_local(completed_ts)
        now_iso = format_iso_local(self.now_fn())

        new_item: Dict[str, Any] = {
            "thread_id": thread_id,
            "thread_title": thread_title,
            "thread_link": self.thread_url(thread_id),
            "task_id": task_id or "",
            "summary": summary,
            "links": links,
            "completed_at": completed_iso,
        }

        projects_map: Dict[str, List[Dict[str, Any]]] = {}
        if self.deliverables_path.is_file():
            try:
                raw_doc = json.loads(self.deliverables_path.read_text(encoding="utf-8"))
                if isinstance(raw_doc, dict) and isinstance(raw_doc.get("projects"), dict):
                    for raw_k, raw_list in raw_doc["projects"].items():
                        ck = canonical_project_root(str(raw_k))
                        if not ck or not isinstance(raw_list, list):
                            continue
                        existing_bucket = projects_map.setdefault(ck, [])
                        for it in raw_list:
                            if isinstance(it, dict):
                                existing_bucket.append(it)
            except Exception as exc:
                self.logger.warning("读取 recent-deliverables.json 失败，将重建: %s", exc)

        current_list = projects_map.get(canon, [])
        filtered: List[Dict[str, Any]] = []
        for it in current_list:
            same_thread = str(it.get("thread_id") or "") == thread_id
            if same_thread:
                if str(it.get("completed_at") or "") == completed_iso:
                    continue
                if task_id and str(it.get("task_id") or "") == task_id:
                    continue
                if str(it.get("summary") or "") == summary:
                    continue
            filtered.append(it)

        combined = [new_item] + filtered
        combined.sort(key=lambda x: parse_iso_ts(str(x.get("completed_at") or "")) or 0.0, reverse=True)
        projects_map[canon] = combined[:MAX_DELIVERABLES_PER_PROJECT]

        out_doc = {
            "version": 1,
            "updated_at": now_iso,
            "projects": projects_map,
        }
        try:
            self.deliverables_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.deliverables_path.parent / f".{self.deliverables_path.name}.tmp.{os.getpid()}.{int(time.time() * 1000) % 100000}"
            tmp_path.write_text(json.dumps(out_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.deliverables_path)
            return True
        except Exception as exc:
            self.logger.warning("原子写入 %s 失败: %s", self.deliverables_path, exc)
            return False

    def _registered_ceo_thread_ids(self) -> set:
        tids: set = set()
        if not self.registry_path.is_file():
            return tids
        try:
            reg = json.loads(self.registry_path.read_text(encoding="utf-8"))
            for entry in reg.get("projects", []):
                if not entry.get("enabled", True):
                    continue
                tid = str(entry.get("main_thread_id") or "").strip()
                if tid:
                    tids.add(tid)
        except Exception as exc:
            self.logger.debug("读取注册表主控集合失败: %s", exc)
        return tids

    def _resolve_ceo_thread(self, conn: sqlite3.Connection, project_id: str, workspace_root: Optional[str]) -> Optional[Tuple[str, str]]:
        # 1. 优先读 ~/.t3/project-main-controls.json
        if workspace_root and self.registry_path.is_file():
            try:
                reg = json.loads(self.registry_path.read_text(encoding="utf-8"))
                norm_root = canonical_project_root(workspace_root) or os.path.abspath(os.path.expanduser(workspace_root))
                for entry in reg.get("projects", []):
                    if not entry.get("enabled", True):
                        continue
                    raw_eroot = str(entry.get("root") or "")
                    eroot = canonical_project_root(raw_eroot) or os.path.abspath(os.path.expanduser(raw_eroot))
                    tid = str(entry.get("main_thread_id") or "").strip()
                    if eroot == norm_root and tid:
                        row = conn.execute(
                            "SELECT thread_id, title FROM orchestration_v2_projection_threads WHERE thread_id = ? AND deleted_at IS NULL AND archived_at IS NULL",
                            (tid,),
                        ).fetchone()
                        if row:
                            return str(row["thread_id"]), str(row["title"])
            except Exception as exc:
                self.logger.debug("解析注册表失败: %s", exc)

        # 2. 回退查 statev2.sqlite 同项目下的主控线程：
        #    同时支持新版 `🧭 <项目名>｜大衍4.x`、`🧠 <项目名>｜大衍3`、旧版 `⭐ <项目名>｜大衍` / `⭐/⭐👑 <项目名>｜主控` 及通用 `｜大衍\d*` / `｜主控`
        rows = conn.execute(
            """
            SELECT thread_id, title, updated_at
            FROM orchestration_v2_projection_threads
            WHERE project_id = ? AND deleted_at IS NULL AND archived_at IS NULL
              AND (
                  title LIKE '🧭%'
                  OR title LIKE '🧠%'
                  OR title LIKE '⭐%'
                  OR title LIKE '👑%'
                  OR title LIKE '%｜大衍%'
                  OR title LIKE '%|大衍%'
                  OR title LIKE '%｜主控%'
                  OR title LIKE '%|主控%'
              )
            ORDER BY updated_at DESC
            """,
            (project_id,),
        ).fetchall()
        candidates: List[Tuple[int, float, str, str]] = []
        for r in rows:
            ttitle = str(r["title"] or "")
            rank = ceo_title_rank(ttitle)
            if rank > 0:
                candidates.append((rank, parse_iso_ts(r["updated_at"]) or 0.0, str(r["thread_id"]), ttitle))
        if candidates:
            candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
            _, _, best_tid, best_title = candidates[0]
            return best_tid, best_title
        return None

    def _classify_run_origin(
        self, conn: sqlite3.Connection, thread_id: str, run_ordinal: int, user_message_id: Optional[str]
    ) -> Tuple[str, Optional[str]]:
        origin, task_label, _, _ = self._inspect_run_origin(conn, thread_id, run_ordinal, user_message_id)
        return origin, task_label

    def _inspect_run_origin(
        self, conn: sqlite3.Connection, thread_id: str, run_ordinal: int, user_message_id: Optional[str]
    ) -> Tuple[str, Optional[str], str, bool]:
        """
        溯源当前轮次的根发起方（自动穿透 `message:thread:...` 后台任务唤醒与 watchdog 自动续跑链）：
        返回 (origin, task_label, pure_task_id, is_relay)
        origin 取值: 'mcp_dispatch' | 'scheduled_task' | 'user_interactive' | 'agent_other'
        """
        cur_umid = str(user_message_id or "")
        cur_ord = run_ordinal
        found_label: Optional[str] = None
        found_task_id: str = ""
        found_relay: bool = False

        for _ in range(10):
            if cur_umid.startswith("message:mcp:"):
                msg_row = conn.execute(
                    "SELECT json_extract(payload_json, '$.text') AS txt FROM orchestration_v2_projection_messages WHERE message_id = ?",
                    (cur_umid,),
                ).fetchone()
                txt = msg_row["txt"] if msg_row else None
                label = self._extract_task_label(txt)
                tid_match = TASK_ID_RE.search(txt) if txt else None
                pure_tid = tid_match.group(1) if tid_match else ""
                is_relay = has_explicit_relay_marker(txt)
                if label and not found_label:
                    found_label = label
                if pure_tid and not found_task_id:
                    found_task_id = pure_tid
                if is_relay:
                    found_relay = True

                is_watchdog_retry = bool(
                    txt
                    and (
                        "[t3-watchdog 自动续跑" in txt
                        or "上一轮因上游连接超时或瞬态断流中断" in txt
                        or "上一轮运行因 Provider 超时" in txt
                    )
                )
                if is_watchdog_retry and cur_ord > 1:
                    prev_failed = conn.execute(
                        """
                        SELECT ordinal, status, json_extract(payload_json, '$.userMessageId') AS umid
                        FROM orchestration_v2_projection_runs
                        WHERE thread_id = ? AND ordinal < ?
                        ORDER BY ordinal DESC LIMIT 1
                        """,
                        (thread_id, cur_ord),
                    ).fetchone()
                    if prev_failed and prev_failed["status"] in ("failed", "interrupted") and prev_failed["umid"]:
                        cur_ord = int(prev_failed["ordinal"])
                        cur_umid = str(prev_failed["umid"])
                        continue
                return "mcp_dispatch", found_label, found_task_id, found_relay
            if cur_umid.startswith("scheduled-task-message:"):
                return "scheduled_task", found_label, found_task_id, False
            if cur_umid.startswith("message:thread:") and cur_ord > 1:
                prev = conn.execute(
                    """
                    SELECT ordinal, json_extract(payload_json, '$.userMessageId') AS umid
                    FROM orchestration_v2_projection_runs
                    WHERE thread_id = ? AND ordinal < ?
                    ORDER BY ordinal DESC LIMIT 1
                    """,
                    (thread_id, cur_ord),
                ).fetchone()
                if prev and prev["umid"]:
                    cur_ord = int(prev["ordinal"])
                    cur_umid = str(prev["umid"])
                    continue
            break

        if cur_umid:
            mrow = conn.execute(
                """
                SELECT json_extract(payload_json, '$.createdBy') AS cb,
                       json_extract(payload_json, '$.text') AS txt
                FROM orchestration_v2_projection_messages
                WHERE message_id = ?
                """,
                (cur_umid,),
            ).fetchone()
            if mrow:
                txt = mrow["txt"]
                label = self._extract_task_label(txt)
                tid_match = TASK_ID_RE.search(txt) if txt else None
                pure_tid = tid_match.group(1) if tid_match else found_task_id
                if mrow["cb"] == "user" or mrow["cb"] is None:
                    return "user_interactive", label or found_label, pure_tid, False
                return "agent_other", label or found_label, pure_tid, has_explicit_relay_marker(txt) or found_relay
        return "user_interactive", found_label, found_task_id, False

    @staticmethod
    def _extract_task_label(text: Optional[str]) -> Optional[str]:
        if not text:
            return None
        tags = []
        m_task = TASK_ID_RE.search(text)
        if m_task:
            tags.append(m_task.group(1))
        m_ticket = TICKET_ID_RE.search(text)
        if m_ticket:
            tags.append(m_ticket.group(1))
        return " / ".join(tags) if tags else None

    def ensure_cursor_initialized(self) -> int:
        with self._connect_ro() as conn:
            row = conn.execute("SELECT COALESCE(MAX(sequence), 0) AS max_seq FROM orchestration_events").fetchone()
            max_seq = int(row["max_seq"]) if row else 0
            if self.state["last_sequence"] is None:
                self.state["last_sequence"] = max_seq
                self.save_state()
                self.logger.info("首次启动初始化游标 last_sequence=%d（不回放历史旧事件）", max_seq)
            elif max_seq < int(self.state["last_sequence"]):
                self.logger.warning("检测到 orchestration_events 压缩重置 (%d -> %d)，同步重置游标", self.state["last_sequence"], max_seq)
                self.state["last_sequence"] = max_seq
                self.save_state()
            return int(self.state["last_sequence"])

    def poll_once(self) -> Dict[str, int]:
        """执行一次增量事件扫描 + 到期冷却/汇流桶推进（由 kqueue 事件或桶到期定时器驱动）。"""
        if not self.db_path.is_file():
            return {"scanned": 0}

        self.ensure_cursor_initialized()
        last_seq = int(self.state["last_sequence"])
        scanned = 0

        with self._connect_ro() as conn:
            # 若 webhook.json 更新了 hubThreadId（如首次唤醒后落盘），动态刷新
            if not self.hub_thread_id:
                self.hub_thread_id = self._discover_hub_thread_id()
            if not self.hub_thread_id:
                st_row = conn.execute(
                    "SELECT thread_id FROM scheduled_tasks WHERE title LIKE '%全局异常与回执收发秘书%' AND thread_id IS NOT NULL LIMIT 1"
                ).fetchone()
                if st_row and st_row["thread_id"]:
                    self.hub_thread_id = str(st_row["thread_id"])

            events = conn.execute(
                """
                SELECT sequence, stream_id, event_type, occurred_at, payload_json
                FROM orchestration_events
                WHERE sequence > ? AND event_type IN ('run.created', 'run.updated')
                ORDER BY sequence ASC
                LIMIT 500
                """,
                (last_seq,),
            ).fetchall()

            for ev in events:
                scanned += 1
                seq = int(ev["sequence"])
                last_seq = seq
                self.state["stats"]["events_scanned"] += 1
                try:
                    payload = json.loads(ev["payload_json"])
                except Exception:
                    continue

                ev_type = str(ev["event_type"])
                thread_id = str(payload.get("threadId") or ev["stream_id"] or "")
                if not thread_id or (self.hub_thread_id and thread_id == self.hub_thread_id):
                    continue

                if ev_type == "run.created":
                    self._handle_run_created(conn, thread_id, payload)
                elif ev_type == "run.updated":
                    status = str(payload.get("status") or "")
                    waiting_for_input = bool(
                        payload.get("waitingForInput")
                        or payload.get("waiting_for_input")
                        or status in ("waiting", "waiting_for_input")
                    )
                    if status in ("failed", "interrupted", "completed", "waiting", "waiting_for_input") or waiting_for_input:
                        self._handle_run_terminal(conn, thread_id, status, payload, waiting_for_input=waiting_for_input)

            self.state["last_sequence"] = last_seq

            # 实时扫描原生 waitingForInput（pending runtime_requests / user_input_request / secret_request）
            if self.config.get("blocked_escalation_enabled", True):
                self._scan_pending_input_requests(conn)

            # 推进到期动作：自动续跑冷却队列、项目 P1 汇流桶、目标驱动自推进队列、离线重试队列
            self._process_due_retries(conn)
            self._process_project_buckets(conn)
            self._process_goal_propulsion(conn)
            self._process_webhook_retry_queue(conn)

        self.save_state()
        if self.config.get("dashboard_enabled", True):
            self.export_dashboard(force=False)
        return {"scanned": scanned, "last_sequence": last_seq}

    def backfill_recent_deliverables(self, limit_per_project: int = MAX_DELIVERABLES_PER_PROJECT) -> Dict[str, int]:
        """只读扫描 statev2.sqlite 近期已完结的执行容器回复，回填/合并至 ~/.t3/recent-deliverables.json。"""
        if not self.db_path.is_file():
            return {"projects": 0, "items": 0}
        per_proj_counts: Dict[str, int] = {}
        collected: List[Tuple[str, str, str, str, str, float]] = []
        with self._connect_ro() as conn:
            rows = conn.execute(
                """
                SELECT r.run_id, r.thread_id, r.ordinal, r.completed_at, r.requested_at, r.payload_json,
                       t.title AS thread_title, t.project_id,
                       p.workspace_root
                FROM orchestration_v2_projection_runs r
                JOIN orchestration_v2_projection_threads t ON t.thread_id = r.thread_id
                LEFT JOIN projection_projects p ON p.project_id = t.project_id
                WHERE r.status = 'completed'
                  AND t.deleted_at IS NULL AND t.archived_at IS NULL
                  AND p.deleted_at IS NULL AND p.workspace_root IS NOT NULL AND p.workspace_root != ''
                ORDER BY COALESCE(r.completed_at, r.requested_at) DESC
                LIMIT 400
                """
            ).fetchall()

            registered_ceo_tids = self._registered_ceo_thread_ids()
            for r in rows:
                tid = str(r["thread_id"])
                ttitle = str(r["thread_title"] or tid)
                if (self.hub_thread_id and tid == self.hub_thread_id) or "全局异常与回执收发秘书" in ttitle:
                    continue
                if is_ceo_title(ttitle) or tid in registered_ceo_tids:
                    continue
                canon = canonical_project_root(str(r["workspace_root"]))
                if not canon:
                    continue
                if per_proj_counts.get(canon, 0) >= limit_per_project * 2:
                    continue

                msg_row = conn.execute(
                    """
                    SELECT json_extract(payload_json, '$.text') AS txt
                    FROM orchestration_v2_projection_turn_items
                    WHERE thread_id = ? AND run_id = ? AND type = 'assistant_message' AND status = 'completed'
                    ORDER BY ordinal DESC LIMIT 1
                    """,
                    (tid, r["run_id"]),
                ).fetchone()
                raw_txt = msg_row["txt"] if msg_row else None
                if not raw_txt or not str(raw_txt).strip():
                    continue

                pj = json.loads(r["payload_json"]) if r["payload_json"] else {}
                umid = str(pj.get("userMessageId") or "")
                _, _, pure_tid, _ = self._inspect_run_origin(conn, tid, int(r["ordinal"] or 0), umid)
                comp_ts = parse_iso_ts(r["completed_at"] or r["requested_at"]) or self.now_fn()
                collected.append((str(r["workspace_root"]), tid, ttitle, pure_tid, str(raw_txt), comp_ts))
                per_proj_counts[canon] = per_proj_counts.get(canon, 0) + 1

        # 按时间正序写入，让最新的条目稳定落在最前并自动去重截断至 5 条
        recorded_cnt = 0
        for ws_root, tid, ttitle, pure_tid, raw_txt, comp_ts in reversed(collected):
            if self._record_recent_deliverable(ws_root, tid, ttitle, pure_tid, raw_txt, comp_ts):
                recorded_cnt += 1

        final_projects = 0
        final_items = 0
        if self.deliverables_path.is_file():
            try:
                doc = json.loads(self.deliverables_path.read_text(encoding="utf-8"))
                projs = doc.get("projects") or {}
                final_projects = len(projs)
                final_items = sum(len(v) for v in projs.values() if isinstance(v, list))
            except Exception:
                pass
        return {"scanned": recorded_cnt, "projects": final_projects, "items": final_items}

    def export_dashboard(self, force: bool = False) -> Optional[Path]:
        now = self.now_fn()
        min_interval = float(self.config.get("dashboard_min_interval_seconds", 1.5))
        if not force and (now - self.last_dashboard_export_at) < min_interval:
            return None
        try:
            from dashboard_exporter import build_live_snapshot, export_dashboard_files

            creds = self.notifier.load_webhook_credentials()
            snap = build_live_snapshot(
                db_path=self.db_path,
                runtime_dir=self.runtime_dir,
                environment_id=self.environment_id,
                watchdog_state=self.state,
                watchdog_config=self.config,
                hub_thread_id=self.hub_thread_id,
                webhook_configured=creds is not None,
                daemon_pid=os.getpid(),
                now_ts=now,
            )
            html_file = self.runtime_dir / "dashboard.html"
            bake_tpl = self.template_path if (force or not html_file.is_file() or (now - self.last_html_bake_at) >= 15.0) else Path("/nonexistent")
            html_path, _ = export_dashboard_files(bake_tpl, self.runtime_dir, snap)
            self.last_dashboard_export_at = now
            if bake_tpl == self.template_path:
                self.last_html_bake_at = now
            return html_path
        except Exception as exc:
            self.logger.warning("导出实时看板快照异常: %s", exc)
            return None

    def _handle_run_created(self, conn: sqlite3.Connection, thread_id: str, payload: Dict[str, Any]) -> None:
        # 若该线程有新 run 启动，取消尚在冷却等待中的旧自动重试；若非 watchdog 自动续跑，清掉遗留的 pending_is_relay
        if thread_id in self.state["pending_retries"]:
            self.logger.info("检测到线程已有新轮次启动，取消待发自动续跑: %s", thread_id)
            self.state["pending_retries"].pop(thread_id, None)

        umid = str(payload.get("userMessageId") or "")
        if umid and not umid.startswith("message:thread:"):
            mrow = conn.execute(
                "SELECT json_extract(payload_json, '$.text') AS txt FROM orchestration_v2_projection_messages WHERE message_id = ?",
                (umid,),
            ).fetchone()
            txt = str(mrow["txt"] or "") if mrow else ""
            is_wd_retry = (
                "[t3-watchdog 自动续跑" in txt
                or "上一轮因上游连接超时或瞬态断流中断" in txt
                or "上一轮运行因 Provider 超时" in txt
            )
            if not is_wd_retry:
                tr_state = self.state["thread_retry_state"].get(thread_id)
                if isinstance(tr_state, dict):
                    tr_state.pop("pending_is_relay", None)
                    tr_state.pop("pending_task_id", None)
                    tr_state.pop("pending_task_label", None)

        # 若是主人亲自发消息，重置该项目连续自动接力计数与目标自推进无进展熔断
        if umid and not umid.startswith(("message:mcp:", "scheduled-task-message:", "message:thread:")):
            trow = conn.execute(
                "SELECT project_id FROM orchestration_v2_projection_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if trow and trow["project_id"]:
                pid_str = str(trow["project_id"])
                self.state["project_relays"].pop(pid_str, None)
                pstate = self.state["project_propulsion"].get(pid_str)
                if isinstance(pstate, dict):
                    pstate["consecutive_count"] = 0
                    pstate["no_progress_streak"] = 0
                    pstate["breaker_tripped_until"] = 0.0

    def _extract_request_detail(self, payload_obj: Any, fallback_kind: str) -> str:
        if isinstance(payload_obj, dict):
            for key in ("question", "prompt", "title", "label", "reason", "description", "message"):
                val = payload_obj.get(key)
                if isinstance(val, str) and val.strip():
                    return clean_digest(val, max_chars=220)
            qs = payload_obj.get("questions")
            if isinstance(qs, list) and qs:
                first_q = qs[0]
                if isinstance(first_q, dict) and first_q.get("question"):
                    return clean_digest(str(first_q["question"]), max_chars=220)
        kind_map = {
            "user_input": "子容器调用了交互问询，等待选择/答复后才能继续",
            "user_input_request": "子容器调用了交互问询，等待选择/答复后才能继续",
            "secret": "子容器请求敏感凭据/密码/Token，等待人工输入后才能继续",
            "secret_request": "子容器请求敏感凭据/密码/Token，等待人工输入后才能继续",
            "approval": "子容器等待敏感操作审批确认后才能继续",
            "approval_request": "子容器等待敏感操作审批确认后才能继续",
        }
        return kind_map.get(fallback_kind, "子容器当前处于等待输入态（waitingForInput），请主控介入核查并转达")

    def _scan_pending_input_requests(self, conn: sqlite3.Connection) -> None:
        """零 Token 扫描 T3 原生 pending runtime_requests 与 user_input/secret/approval 阻塞项。"""
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        pending_hits: List[Tuple[str, str, str, str]] = []  # (dedupe_key, thread_id, kind, detail)

        if "orchestration_v2_projection_runtime_requests" in tables:
            rr_rows = conn.execute(
                """
                SELECT runtime_request_id, thread_id, kind, payload_json
                FROM orchestration_v2_projection_runtime_requests
                WHERE resolved_at IS NULL
                  AND status IN ('pending', 'open', 'waiting', 'requested')
                """
            ).fetchall()
            for r in rr_rows:
                rr_id = str(r["runtime_request_id"])
                tid = str(r["thread_id"] or "")
                kind = str(r["kind"] or "user_input")
                pobj = None
                try:
                    pobj = json.loads(r["payload_json"]) if r["payload_json"] else None
                except Exception:
                    pass
                pending_hits.append((f"rtreq:{rr_id}", tid, kind, self._extract_request_detail(pobj, kind)))

        if "orchestration_v2_projection_turn_items" in tables:
            ti_rows = conn.execute(
                """
                SELECT turn_item_id, thread_id, type, payload_json
                FROM orchestration_v2_projection_turn_items
                WHERE type IN ('user_input_request', 'secret_request', 'approval_request')
                  AND status IN ('pending', 'running', 'waiting', 'in_progress', 'requested')
                """
            ).fetchall()
            for r in ti_rows:
                ti_id = str(r["turn_item_id"])
                tid = str(r["thread_id"] or "")
                kind = str(r["type"] or "user_input_request")
                pobj = None
                try:
                    pobj = json.loads(r["payload_json"]) if r["payload_json"] else None
                except Exception:
                    pass
                pending_hits.append((f"titem:{ti_id}", tid, kind, self._extract_request_detail(pobj, kind)))

        if not pending_hits:
            return

        seen_threads_this_pass: set = set()
        for dedupe_key, tid, kind, detail in pending_hits:
            if not tid or (self.hub_thread_id and tid == self.hub_thread_id):
                continue
            if dedupe_key in self.state["processed_blocked_events"]:
                continue
            if tid in seen_threads_this_pass:
                self.state["processed_blocked_events"][dedupe_key] = self.now_fn()
                continue

            trow = conn.execute(
                """
                SELECT t.thread_id, t.project_id, t.title AS thread_title, t.deleted_at, t.archived_at,
                       p.title AS project_title, p.workspace_root
                FROM orchestration_v2_projection_threads t
                LEFT JOIN projection_projects p ON p.project_id = t.project_id
                WHERE t.thread_id = ?
                """,
                (tid,),
            ).fetchone()
            if not trow or trow["deleted_at"] is not None or trow["archived_at"] is not None:
                self.state["processed_blocked_events"][dedupe_key] = self.now_fn()
                continue

            ttitle = str(trow["thread_title"] or tid)
            if "全局异常与回执收发秘书" in ttitle or is_ceo_title(ttitle):
                self.state["processed_blocked_events"][dedupe_key] = self.now_fn()
                continue

            pid = str(trow["project_id"] or "")
            ptitle = str(trow["project_title"] or "未命名项目")
            ws_root = str(trow["workspace_root"]) if trow["workspace_root"] else None
            ceo_info = self._resolve_ceo_thread(conn, pid, ws_root) if pid else None
            if not ceo_info or ceo_info[0] == tid:
                self.state["processed_blocked_events"][dedupe_key] = self.now_fn()
                continue

            self.state["processed_blocked_events"][dedupe_key] = self.now_fn()
            seen_threads_this_pass.add(tid)
            self._escalate_blocked_to_ceo(
                thread_id=tid,
                thread_title=ttitle,
                project_id=pid,
                project_title=ptitle,
                ceo_info=ceo_info,
                task_label=None,
                blocked_source="waiting_for_input",
                blocked_tag=f"原生等待输入 ({kind})",
                excerpt=detail,
                dedupe_seed=dedupe_key,
            )

    def _ceo_already_notified_by_subagent(
        self,
        conn: sqlite3.Connection,
        ceo_thread_id: str,
        worker_thread_id: str,
        worker_title: str,
        started_ts: Optional[float],
    ) -> bool:
        """检查子容器是否已在本轮内主动通过 t3_thread_send 向 CEO 发送了阻塞上报，避免重复唤醒。"""
        if not ceo_thread_id:
            return False
        since_ts = (started_ts - 5.0) if started_ts else (self.now_fn() - 180.0)
        rows = conn.execute(
            """
            SELECT message_id, payload_json
            FROM orchestration_v2_projection_messages
            WHERE thread_id = ? AND role = 'user' AND message_id LIKE 'message:mcp:%'
            ORDER BY rowid DESC LIMIT 6
            """,
            (ceo_thread_id,),
        ).fetchall()
        for r in rows:
            try:
                p = json.loads(r["payload_json"])
            except Exception:
                continue
            created_ts = parse_iso_ts(p.get("createdAt") or p.get("updatedAt"))
            if created_ts is not None and created_ts < since_ts:
                continue
            txt = str(p.get("text") or "")
            mentions_worker = (worker_thread_id in txt) or (worker_title and worker_title in txt)
            has_block_kw = any(k in txt for k in ("阻塞上报", "需主控介入", "BLOCKED_NEED_CEO", "NEEDS_INFO"))
            if mentions_worker and has_block_kw:
                return True
        return False

    def _escalate_blocked_to_ceo(
        self,
        thread_id: str,
        thread_title: str,
        project_id: str,
        project_title: str,
        ceo_info: Tuple[str, str],
        task_label: Optional[str],
        blocked_source: str,
        blocked_tag: str,
        excerpt: str,
        dedupe_seed: str,
    ) -> None:
        """
        最高优先级阻塞/缺信息秒级穿透闸：
        无条件绕过单棒静默过滤、proactive_enabled=false、90s 栅栏与接力上限，立即唤醒本项目 CEO。
        """
        ceo_tid, ceo_title = ceo_info
        link = self.thread_link(thread_title, thread_id)
        t_tag = f"（`{task_label}`）" if task_label else ""
        batch_id = "blocked-" + hashlib.sha1(f"{thread_id}:{dedupe_seed}".encode("utf-8")).hexdigest()[:16]

        brief_md = "\n".join(
            [
                f"🚨【子容器阻塞/缺信息秒级穿透上报】（项目：`{project_title}`｜来源：`{blocked_tag}`）",
                "",
                f"- **卡住的执行容器**：{link}{t_tag}",
                f"- **卡点 / 所需信息摘要**：{excerpt}",
                "",
                "> **CEO 单口处置指引（老板只看你，不看子会话）**：",
                "> 1. 请先按自主决策铁律判断是否可自行解阻（查已有配置/换零成本合规替代路径直接推进）；",
                "> 2. 确需老板提供信息/凭据/扫码/接码或拍板时，请立刻用最精炼 1–3 行直接向老板转达精确断点与最小化诉求；",
                "> 3. 拿到老板回复后，请第一时间原样续传上述子容器继续推进。",
            ]
        )

        payload_obj = {
            "project_id": project_id,
            "project_title": project_title,
            "ceo_thread_id": ceo_tid,
            "brief_request_id": batch_id,
            "trigger_reason": "blocked_escalation",
            "priority": "high",
            "blocked_source": blocked_source,
            "blocked_thread_id": thread_id,
            "brief_markdown": brief_md,
        }
        ok, detail = self.notifier.post_webhook(
            action="deliver_brief",
            batch_id=batch_id,
            coalesce_key=f"blocked:{thread_id}",
            payload_obj=payload_obj,
        )
        if self.config.get("notify_macos_on_fatal", True):
            self.notifier.send_macos(
                title=f"🚧 T3 子容器阻塞需介入：{project_title}",
                subtitle=f"{thread_title} · {blocked_tag}",
                message=excerpt[:120],
                sound=True,
            )

        if ok:
            self.state["stats"]["blocked_escalations_sent"] = int(
                self.state["stats"].get("blocked_escalations_sent") or 0
            ) + 1
            self.state["stats"]["ceo_briefs_sent"] = int(self.state["stats"].get("ceo_briefs_sent") or 0) + 1
            self.append_ledger(
                {
                    "lane": "P0_blocked_escalated",
                    "project": project_title,
                    "ceo_thread_id": ceo_tid,
                    "thread_id": thread_id,
                    "thread_title": thread_title,
                    "blocked_source": blocked_source,
                    "blocked_tag": blocked_tag,
                    "batch_id": batch_id,
                }
            )
            self.logger.info("🚨 阻塞穿透已秒级唤醒 [%s] CEO (%s): %s [%s]", project_title, ceo_title, thread_title, blocked_tag)
        else:
            self.logger.warning("阻塞穿透 Webhook 投递暂败 (%s)，转入高优离线重试队列", detail)
            self._enqueue_webhook_retry(
                "deliver_brief",
                batch_id,
                f"blocked:{thread_id}",
                payload_obj,
                ttl_sec=int(self.config.get("offline_retry_ttl_brief_seconds", 7200)),
            )

    def _handle_run_terminal(
        self,
        conn: sqlite3.Connection,
        thread_id: str,
        status: str,
        run_payload: Dict[str, Any],
        waiting_for_input: bool = False,
    ) -> None:
        run_id = str(run_payload.get("id") or "")
        if not run_id:
            return
        dedupe_suffix = "waiting_input" if (waiting_for_input and status not in ("completed", "failed", "interrupted")) else status
        dedupe_key = f"{run_id}:{dedupe_suffix}"
        if dedupe_key in self.state["processed_runs"]:
            return
        self.state["processed_runs"][dedupe_key] = self.now_fn()

        trow = conn.execute(
            """
            SELECT t.thread_id, t.project_id, t.title AS thread_title, t.deleted_at, t.archived_at,
                   p.title AS project_title, p.workspace_root
            FROM orchestration_v2_projection_threads t
            LEFT JOIN projection_projects p ON p.project_id = t.project_id
            WHERE t.thread_id = ?
            """,
            (thread_id,),
        ).fetchone()
        if not trow or trow["deleted_at"] is not None:
            return

        thread_title = str(trow["thread_title"] or thread_id)
        if "全局异常与回执收发秘书" in thread_title:
            return

        project_id = str(trow["project_id"] or "")
        project_title = str(trow["project_title"] or "未命名项目")
        workspace_root = str(trow["workspace_root"]) if trow["workspace_root"] else None
        run_ordinal = int(run_payload.get("ordinal") or 0)
        umid = str(run_payload.get("userMessageId") or "")
        started_ts = parse_iso_ts(run_payload.get("startedAt") or run_payload.get("requestedAt"))
        completed_ts = parse_iso_ts(run_payload.get("completedAt")) or self.now_fn()
        duration_sec = (completed_ts - started_ts) if started_ts else None

        ceo_info = self._resolve_ceo_thread(conn, project_id, workspace_root) if project_id else None
        is_ceo = is_ceo_title(thread_title) or bool(ceo_info and ceo_info[0] == thread_id)
        origin, task_label, pure_task_id, is_relay = self._inspect_run_origin(conn, thread_id, run_ordinal, umid)

        # 原生 waitingForInput / waiting 状态：直接走最高优阻塞穿透闸
        if waiting_for_input and not is_ceo and ceo_info and ceo_info[0] != thread_id:
            if self.config.get("blocked_escalation_enabled", True):
                msg_row = conn.execute(
                    """
                    SELECT json_extract(payload_json, '$.text') AS txt
                    FROM orchestration_v2_projection_turn_items
                    WHERE thread_id = ? AND run_id = ? AND type = 'assistant_message'
                    ORDER BY ordinal DESC LIMIT 1
                    """,
                    (thread_id, run_id),
                ).fetchone()
                raw_txt = msg_row["txt"] if msg_row else None
                excerpt = extract_deliverable_summary(raw_txt, max_chars=220) if raw_txt else "子容器处于 waitingForInput 等待输入状态，请介入核查并转达老板。"
                self._escalate_blocked_to_ceo(
                    thread_id=thread_id,
                    thread_title=thread_title,
                    project_id=project_id,
                    project_title=project_title,
                    ceo_info=ceo_info,
                    task_label=task_label,
                    blocked_source="waiting_for_input",
                    blocked_tag="waitingForInput",
                    excerpt=excerpt,
                    dedupe_seed=f"waitrun:{run_id}",
                )
            return

        if status == "completed":
            self._on_run_completed(
                conn=conn,
                thread_id=thread_id,
                thread_title=thread_title,
                project_id=project_id,
                project_title=project_title,
                workspace_root=workspace_root,
                run_id=run_id,
                run_ordinal=run_ordinal,
                started_ts=started_ts,
                completed_ts=completed_ts,
                duration_sec=duration_sec,
                is_ceo=is_ceo,
                ceo_info=ceo_info,
                origin=origin,
                task_label=task_label,
                pure_task_id=pure_task_id,
                is_relay=is_relay,
            )
        elif status in ("failed", "interrupted"):
            self._on_run_failed_or_interrupted(
                conn=conn,
                thread_id=thread_id,
                thread_title=thread_title,
                project_id=project_id,
                project_title=project_title,
                workspace_root=workspace_root,
                run_id=run_id,
                run_ordinal=run_ordinal,
                started_ts=started_ts,
                status=status,
                duration_sec=duration_sec,
                is_ceo=is_ceo,
                ceo_info=ceo_info,
                origin=origin,
                task_label=task_label,
                pure_task_id=pure_task_id,
                is_relay=is_relay,
            )

    def _on_run_completed(
        self,
        conn: sqlite3.Connection,
        thread_id: str,
        thread_title: str,
        project_id: str,
        project_title: str,
        workspace_root: Optional[str],
        run_id: str,
        run_ordinal: int,
        started_ts: Optional[float],
        completed_ts: float,
        duration_sec: Optional[float],
        is_ceo: bool,
        ceo_info: Optional[Tuple[str, str]],
        origin: str,
        task_label: Optional[str],
        pure_task_id: str = "",
        is_relay: bool = False,
    ) -> None:
        # 消费此前的自愈记录并清零连续失败计数（透传续跑前的 task_label / task_id / relay 标记）
        tr_state = self.state["thread_retry_state"].get(thread_id) or {}
        heal_note = tr_state.pop("pending_heal_note", None)
        saved_task_label = tr_state.pop("pending_task_label", None)
        saved_task_id = tr_state.pop("pending_task_id", None)
        saved_is_relay = bool(tr_state.pop("pending_is_relay", False))
        if not task_label and saved_task_label:
            task_label = saved_task_label
        if not pure_task_id and saved_task_id:
            pure_task_id = str(saved_task_id)
        if saved_is_relay:
            is_relay = True
        if tr_state:
            tr_state["consecutive_failures"] = 0
            self.state["thread_retry_state"][thread_id] = tr_state

        msg_row = conn.execute(
            """
            SELECT json_extract(payload_json, '$.text') AS txt
            FROM orchestration_v2_projection_turn_items
            WHERE thread_id = ? AND run_id = ? AND type = 'assistant_message' AND status = 'completed'
            ORDER BY ordinal DESC LIMIT 1
            """,
            (thread_id, run_id),
        ).fetchone()
        raw_assistant_text = msg_row["txt"] if msg_row else None
        digest = clean_digest(raw_assistant_text)

        is_execution_container = not is_ceo and (ceo_info is None or ceo_info[0] != thread_id)

        # 0. 最高优先级：阻塞/缺信息秒级穿透闸（绕过一切静默过滤与 proactive_enabled=false）
        if (
            self.config.get("blocked_escalation_enabled", True)
            and is_execution_container
            and ceo_info is not None
        ):
            blocked = detect_blocked_reply(raw_assistant_text)
            if blocked:
                if self._ceo_already_notified_by_subagent(conn, ceo_info[0], thread_id, thread_title, started_ts):
                    self.append_ledger(
                        {
                            "lane": "P2_blocked_already_reported",
                            "project": project_title,
                            "thread_id": thread_id,
                            "thread_title": thread_title,
                            "run_id": run_id,
                            "blocked_source": blocked["source"],
                        }
                    )
                    self.logger.info("子容器本轮已自行向 CEO 发送阻塞上报，watchdog 去重跳过 [%s] %s", project_title, thread_title)
                else:
                    self._escalate_blocked_to_ceo(
                        thread_id=thread_id,
                        thread_title=thread_title,
                        project_id=project_id,
                        project_title=project_title,
                        ceo_info=ceo_info,
                        task_label=task_label,
                        blocked_source=blocked["source"],
                        blocked_tag=blocked["tag"],
                        excerpt=blocked["excerpt"],
                        dedupe_seed=f"run:{run_id}",
                    )
                return

        # 1. 任何非主控执行容器正常完工（无论 terminal 还是 relay），零 Token 静默落盘 ~/.t3/recent-deliverables.json
        deliv_links = extract_deliverable_links(raw_assistant_text)
        if is_execution_container and workspace_root:
            recorded = self._record_recent_deliverable(
                workspace_root=workspace_root,
                thread_id=thread_id,
                thread_title=thread_title,
                task_id=pure_task_id,
                raw_assistant_text=raw_assistant_text,
                completed_ts=completed_ts,
            )
            if recorded:
                self.state["stats"]["silent_completions_recorded"] = int(
                    self.state["stats"].get("silent_completions_recorded") or 0
                ) + 1

        # 2. 防死循环基础门禁：仅 MCP 主控派发的非主控执行容器有资格评估接力唤醒
        base_staging_allowed = (
            bool(self.config.get("completion_staging_enabled", True))
            and is_execution_container
            and ceo_info is not None
            and origin == "mcp_dispatch"
            and project_id not in set(self.config.get("no_completion_staging_project_ids") or [])
        )

        if not base_staging_allowed:
            self.append_ledger(
                {
                    "lane": "P2_silent",
                    "event": "run_completed",
                    "project": project_title,
                    "thread_id": thread_id,
                    "thread_title": thread_title,
                    "run_id": run_id,
                    "origin": origin,
                    "duration": format_duration(duration_sec),
                    "heal_note": heal_note,
                }
            )
            # 若非主控执行容器（如人工/定时续推）完工且项目开启主动推进，也允许排队检查目标自推进
            if is_execution_container and ceo_info is not None and workspace_root and origin != "scheduled_task":
                self._schedule_goal_propulsion_check(
                    project_id=project_id,
                    project_title=project_title,
                    workspace_root=workspace_root,
                    ceo_info=ceo_info,
                    thread_id=thread_id,
                    thread_title=thread_title,
                    task_label=task_label,
                    summary=extract_deliverable_summary(raw_assistant_text, max_chars=140),
                    links=deliv_links,
                )
            return

        # 3. 静默过滤闸（Silence Filter Gate）：普通单棒（未显式声明 relay）默认静默收口，不唤醒主控复读；
        #    同时排队零 Token 评估目标驱动事件自推进续力（仅在开启主动推进+周目标<100%+前线全空+过熔断时唤醒 CEO）
        if bool(self.config.get("relay_only_completion_wakeup", True)) and not is_relay:
            self.append_ledger(
                {
                    "lane": "P2_silent_completed",
                    "event": "terminal_completed_silenced",
                    "project": project_title,
                    "thread_id": thread_id,
                    "thread_title": thread_title,
                    "run_id": run_id,
                    "task_label": task_label,
                    "duration": format_duration(duration_sec),
                    "heal_note": heal_note,
                }
            )
            self.logger.info("静默过滤闸：单棒完工不唤醒主控，已零 Token 落盘交付 [%s] %s", project_title, thread_title)
            if workspace_root:
                self._schedule_goal_propulsion_check(
                    project_id=project_id,
                    project_title=project_title,
                    workspace_root=workspace_root,
                    ceo_info=ceo_info,
                    thread_id=thread_id,
                    thread_title=thread_title,
                    task_label=task_label,
                    summary=extract_deliverable_summary(raw_assistant_text, max_chars=140),
                    links=deliv_links,
                )
            return

        # 4. 项目主动推进总开关检查：proactive_enabled == false 时，非异常 relay 唤醒一并静默跳过
        if not self.is_project_proactive_enabled(workspace_root):
            self.state["stats"]["proactive_suppressed_relays"] = int(
                self.state["stats"].get("proactive_suppressed_relays") or 0
            ) + 1
            self.append_ledger(
                {
                    "lane": "P2_proactive_suppressed",
                    "event": "relay_suppressed_proactive_disabled",
                    "project": project_title,
                    "thread_id": thread_id,
                    "thread_title": thread_title,
                    "run_id": run_id,
                    "task_label": task_label,
                    "duration": format_duration(duration_sec),
                    "heal_note": heal_note,
                }
            )
            self.logger.info("主动推进已暂停（proactive_enabled=false），静默跳过非异常接力唤醒 [%s] %s", project_title, thread_title)
            return

        now = self.now_fn()
        ceo_tid, ceo_title = ceo_info
        bucket = self.state["project_buckets"].get(project_id)
        if not bucket:
            bucket = {
                "project_id": project_id,
                "project_title": project_title,
                "workspace_root": workspace_root,
                "ceo_thread_id": ceo_tid,
                "ceo_title": ceo_title,
                "first_at": now,
                "last_at": now,
                "next_check_at": now + float(self.config["all_settled_quiet_seconds"]),
                "urgent": False,
                "items": [],
                "failures": [],
            }
            self.state["project_buckets"][project_id] = bucket

        bucket["ceo_thread_id"] = ceo_tid
        bucket["ceo_title"] = ceo_title
        if workspace_root:
            bucket["workspace_root"] = workspace_root
        bucket["last_at"] = now
        bucket["next_check_at"] = now + (
            min(15.0, float(self.config["all_settled_quiet_seconds"]))
            if bucket.get("urgent")
            else float(self.config["all_settled_quiet_seconds"])
        )
        # 若同一线程在同一批次内连续完成多小轮，保留首轮自愈记录与任务编号并更新最新摘要
        prev_for_tid = next((it for it in bucket["items"] if it.get("thread_id") == thread_id), None)
        if prev_for_tid:
            if not heal_note and prev_for_tid.get("heal_note"):
                heal_note = prev_for_tid["heal_note"]
            if not task_label and prev_for_tid.get("task_label"):
                task_label = prev_for_tid["task_label"]
        bucket["items"] = [it for it in bucket["items"] if it.get("thread_id") != thread_id]
        bucket["items"].append(
            {
                "thread_id": thread_id,
                "thread_title": thread_title,
                "link": self.thread_link(thread_title, thread_id),
                "run_id": run_id,
                "ordinal": run_ordinal,
                "task_label": task_label,
                "duration": format_duration(duration_sec),
                "digest": digest,
                "heal_note": heal_note,
                "completed_at": now,
                "is_relay": True,
            }
        )
        self.append_ledger(
            {
                "lane": "P1_staged",
                "event": "relay_completed_staged",
                "project": project_title,
                "thread_title": thread_title,
                "task_label": task_label,
                "duration": format_duration(duration_sec),
                "heal_note": heal_note,
            }
        )
        self.logger.info("P1 显式接力入桶待汇流 [%s] %s (%s)", project_title, thread_title, task_label or f"ordinal:{run_ordinal}")

    def _schedule_goal_propulsion_check(
        self,
        project_id: str,
        project_title: str,
        workspace_root: str,
        ceo_info: Tuple[str, str],
        thread_id: str,
        thread_title: str,
        task_label: Optional[str],
        summary: str,
        links: List[Dict[str, str]],
    ) -> None:
        if not self.config.get("goal_propulsion_enabled", False):
            return
        if project_id in set(self.config.get("no_goal_propulsion_project_ids") or []):
            return
        now = self.now_fn()
        settle = max(0.0, float(self.config.get("goal_propulsion_settle_seconds", 30)))
        self.state["pending_propulsion"][project_id] = {
            "due_at": now + settle,
            "project_id": project_id,
            "project_title": project_title,
            "workspace_root": workspace_root,
            "ceo_thread_id": ceo_info[0],
            "ceo_title": ceo_info[1],
            "last_thread_id": thread_id,
            "last_thread_title": thread_title,
            "last_task_label": task_label,
            "last_summary": summary,
            "last_links": links,
        }

    def _process_goal_propulsion(self, conn: sqlite3.Connection) -> None:
        """
        目标驱动事件自推进续力引擎（严格 4 条件 + 4 重防风暴熔断）：
        1. proactive_enabled == true；
        2. 当前自然周存在未达标目标（weighted_completion_rate < 100%）；
        3. 本项目前线已全空（无其他 running/queued 容器、无 pending_retries、无待发 bucket、CEO 空闲）；
        4. 通过冷却窗（>=15m）、单日上限、连续上限与「连续 N 次无进展熔断换打法升级」。
        """
        if not self.config.get("goal_propulsion_enabled", False):
            self.state["pending_propulsion"].clear()
            return

        now = self.now_fn()
        in_global_outage = now < float(self.state.get("global_outage_until") or 0.0)
        today_str = dt.datetime.fromtimestamp(now).astimezone().strftime("%Y-%m-%d")

        for project_id in list(self.state["pending_propulsion"].keys()):
            pending = self.state["pending_propulsion"][project_id]
            if now < float(pending.get("due_at") or 0.0):
                continue
            self.state["pending_propulsion"].pop(project_id, None)

            if in_global_outage:
                continue

            project_title = str(pending.get("project_title") or project_id)
            workspace_root = pending.get("workspace_root")
            resolved_ceo = self._resolve_ceo_thread(conn, project_id, workspace_root)
            ceo_tid = resolved_ceo[0] if resolved_ceo else str(pending.get("ceo_thread_id") or "")
            if not ceo_tid:
                continue

            # 条件 1：项目主动推进开关必须为开启态
            if not self.is_project_proactive_enabled(workspace_root):
                self.append_ledger(
                    {
                        "lane": "P2_propulsion_skipped",
                        "reason": "proactive_disabled",
                        "project": project_title,
                    }
                )
                continue

            # 条件 2：当前自然周存在有效未达标目标（< 100%）
            goal_info = inspect_weekly_goal_state(workspace_root, now)
            if not goal_info.get("eligible"):
                self.append_ledger(
                    {
                        "lane": "P2_propulsion_skipped",
                        "reason": goal_info.get("reason", "goal_not_eligible"),
                        "project": project_title,
                    }
                )
                continue

            # 条件 3：前线彻底空闲（无 running/queued 执行容器、CEO 空闲、无待重试或待汇流桶）
            if project_id in self.state["project_buckets"]:
                continue
            if any(str(pr.get("project_id") or "") == project_id for pr in self.state["pending_retries"].values()):
                continue
            ceo_busy = conn.execute(
                "SELECT 1 FROM orchestration_v2_projection_runs WHERE thread_id = ? AND status IN ('running', 'queued') LIMIT 1",
                (ceo_tid,),
            ).fetchone()
            if ceo_busy:
                continue
            running_rows = conn.execute(
                """
                SELECT DISTINCT t.thread_id, t.title
                FROM orchestration_v2_projection_runs r
                JOIN orchestration_v2_projection_threads t ON t.thread_id = r.thread_id
                WHERE t.project_id = ?
                  AND t.deleted_at IS NULL AND t.archived_at IS NULL
                  AND r.status IN ('running', 'queued')
                  AND t.thread_id != ?
                """,
                (project_id, ceo_tid),
            ).fetchall()
            active_workers = [
                r["thread_id"]
                for r in running_rows
                if str(r["thread_id"]) != (self.hub_thread_id or "") and not is_ceo_title(r["title"])
            ]
            if active_workers:
                self.append_ledger(
                    {
                        "lane": "P2_propulsion_skipped",
                        "reason": "frontline_still_running",
                        "project": project_title,
                        "active_workers": len(active_workers),
                    }
                )
                continue

            # 条件 4：严格防风暴熔断（冷却窗 + 单日上限 + 连续上限 + 连续无进展熔断升级）
            pstate = self.state["project_propulsion"].setdefault(
                project_id,
                {
                    "last_propulsion_at": 0.0,
                    "daily_date": today_str,
                    "daily_count": 0,
                    "consecutive_count": 0,
                    "no_progress_streak": 0,
                    "last_rate": None,
                    "last_link_urls": [],
                    "breaker_tripped_until": 0.0,
                },
            )
            if pstate.get("daily_date") != today_str:
                pstate["daily_date"] = today_str
                pstate["daily_count"] = 0

            cur_rate = float(goal_info["rate"])
            prev_rate = pstate.get("last_rate")
            prev_links = set(pstate.get("last_link_urls") or [])
            cur_links = {str(lk.get("url")) for lk in (pending.get("last_links") or []) if lk.get("url")}
            rate_improved = prev_rate is not None and cur_rate > float(prev_rate) + 0.01
            has_new_links = bool(cur_links - prev_links)

            if rate_improved:
                pstate["no_progress_streak"] = 0
                pstate["consecutive_count"] = 0
                pstate["breaker_tripped_until"] = 0.0

            # 4a. 若无进展熔断期仍生效，严格禁止原地空转
            if now < float(pstate.get("breaker_tripped_until") or 0.0):
                self.append_ledger(
                    {
                        "lane": "P2_propulsion_skipped",
                        "reason": "stagnation_breaker_active",
                        "project": project_title,
                        "rate": cur_rate,
                    }
                )
                continue

            # 4b. 冷却窗校验（默认 >= 15 分钟）
            cooldown_sec = float(self.config.get("goal_propulsion_cooldown_seconds", 900))
            last_prop_at = float(pstate.get("last_propulsion_at") or 0.0)
            if last_prop_at > 0 and (now - last_prop_at) < cooldown_sec:
                self.append_ledger(
                    {
                        "lane": "P2_propulsion_skipped",
                        "reason": "cooldown_active",
                        "project": project_title,
                        "remaining_sec": round(cooldown_sec - (now - last_prop_at), 1),
                    }
                )
                continue

            # 4c. 单日/连续推进上限校验
            daily_cap = int(self.config.get("goal_propulsion_daily_cap", 6))
            consec_cap = int(self.config.get("goal_propulsion_consecutive_cap", 4))
            if int(pstate.get("daily_count") or 0) >= daily_cap or int(pstate.get("consecutive_count") or 0) >= consec_cap:
                self.append_ledger(
                    {
                        "lane": "P2_propulsion_skipped",
                        "reason": "propulsion_cap_reached",
                        "project": project_title,
                        "daily_count": pstate.get("daily_count"),
                        "consecutive_count": pstate.get("consecutive_count"),
                    }
                )
                continue

            # 4d. 连续无进展判定与熔断换打法升级
            propulsion_mode = "auto_continue"
            max_no_prog = int(self.config.get("goal_propulsion_max_no_progress_streak", 2))
            if last_prop_at > 0 and not rate_improved and not has_new_links:
                pstate["no_progress_streak"] = int(pstate.get("no_progress_streak") or 0) + 1
            elif has_new_links:
                pstate["no_progress_streak"] = 0

            if int(pstate.get("no_progress_streak") or 0) >= max_no_prog:
                propulsion_mode = "stagnation_pivot"
                breaker_cd = float(self.config.get("goal_propulsion_breaker_cooldown_seconds", 21600))
                pstate["breaker_tripped_until"] = now + breaker_cd
                self.state["stats"]["propulsion_breakers_tripped"] = int(
                    self.state["stats"].get("propulsion_breakers_tripped") or 0
                ) + 1

            # 组装轻量 goal_propulsion 信号唤醒 CEO
            last_link = self.thread_link(
                str(pending.get("last_thread_title") or pending.get("last_thread_id") or "执行容器"),
                str(pending.get("last_thread_id") or ""),
            )
            t_tag = f"（`{pending['last_task_label']}`）" if pending.get("last_task_label") else ""
            unfinished_lines = [
                f"  - `{g['id']}` {g['title']}：当前 `{g['rate']}%`"
                for g in (goal_info.get("unfinished_goals") or [])
            ]
            if propulsion_mode == "stagnation_pivot":
                header = f"⚠️【目标自推进无进展熔断升级 · 请换打法破局】（项目：`{project_title}`｜`{goal_info['week_id']}` 完成率 `{cur_rate}%`）"
                guidance = (
                    "> **熔断提示**：连续 "
                    f"`{pstate['no_progress_streak']}` 轮自推进后，本周目标完成率与有效交付链接均无实质增量；已自动熔断原地自推进 "
                    f"`{int(float(self.config.get('goal_propulsion_breaker_cooldown_seconds', 21600)) // 3600)} 小时`。\n"
                    "> 请 CEO 立即复盘根因并**更换高杠杆打法/渠道破局**，或判断若确已撞到外部硬卡死则一次性精炼请示老板（老板发言或目标进展提升后自动解除熔断）。"
                )
            else:
                header = f"🚀【目标驱动自推进续力信号】（项目：`{project_title}`｜`{goal_info['week_id']}` 完成率 `{cur_rate}%`｜前线已空闲）"
                guidance = (
                    "> **静默自推进指引**：本项目已开启主动推进、本周目标未达 `100%` 且当前前线已无 `running` 执行容器。"
                    "请遵循自主决策铁律，**静默决定并直接续派最高杠杆下一棒**（默认单棒 `terminal` 零回调），推进中间过程**无需向老板刷屏播报**。"
                )

            lines = [
                header,
                "",
                f"- **刚收口容器**：{last_link}{t_tag}",
                f"- **刚完结摘要**：{pending.get('last_summary') or '已完成本轮交付'}",
                f"- **当前周目标进度**：`{goal_info['week_id']}` 加权完成率 **`{cur_rate}%`**（前线在跑：`0` 条）",
            ]
            if unfinished_lines:
                lines.append("- **优先攻坚未达标目标**：")
                lines.extend(unfinished_lines)
            lines.extend(["", guidance])
            brief_md = "\n".join(lines)

            batch_id = "propel-" + hashlib.sha1(f"{project_id}:{int(now)}:{propulsion_mode}".encode("utf-8")).hexdigest()[:16]
            payload_obj = {
                "project_id": project_id,
                "project_title": project_title,
                "ceo_thread_id": ceo_tid,
                "brief_request_id": batch_id,
                "trigger_reason": "goal_propulsion",
                "propulsion_mode": propulsion_mode,
                "week_id": goal_info["week_id"],
                "weighted_completion_rate": cur_rate,
                "brief_markdown": brief_md,
            }
            ok, detail = self.notifier.post_webhook(
                action="deliver_brief",
                batch_id=batch_id,
                coalesce_key=f"propel:{project_id}",
                payload_obj=payload_obj,
            )

            pstate["last_propulsion_at"] = now
            pstate["daily_count"] = int(pstate.get("daily_count") or 0) + 1
            pstate["consecutive_count"] = int(pstate.get("consecutive_count") or 0) + 1
            pstate["last_rate"] = cur_rate
            pstate["last_link_urls"] = sorted(prev_links | cur_links)[-30:]

            if ok:
                self.state["stats"]["goal_propulsions_sent"] = int(
                    self.state["stats"].get("goal_propulsions_sent") or 0
                ) + 1
                self.state["stats"]["ceo_briefs_sent"] = int(self.state["stats"].get("ceo_briefs_sent") or 0) + 1
                self.append_ledger(
                    {
                        "lane": "P1_propulsion_breaker_escalated" if propulsion_mode == "stagnation_pivot" else "P1_goal_propulsion",
                        "project": project_title,
                        "ceo_thread_id": ceo_tid,
                        "week_id": goal_info["week_id"],
                        "rate": cur_rate,
                        "propulsion_mode": propulsion_mode,
                        "batch_id": batch_id,
                    }
                )
                self.logger.info("🚀 目标驱动自推进已唤醒 [%s] CEO (%s, rate=%s%%)", project_title, propulsion_mode, cur_rate)
            else:
                self.logger.warning("目标驱动自推进 Webhook 投递暂败 (%s)，转入离线重试队列", detail)
                self._enqueue_webhook_retry(
                    "deliver_brief",
                    batch_id,
                    f"propel:{project_id}",
                    payload_obj,
                    ttl_sec=int(self.config.get("offline_retry_ttl_brief_seconds", 7200)),
                )

    def _on_run_failed_or_interrupted(
        self,
        conn: sqlite3.Connection,
        thread_id: str,
        thread_title: str,
        project_id: str,
        project_title: str,
        workspace_root: Optional[str],
        run_id: str,
        run_ordinal: int,
        started_ts: Optional[float],
        status: str,
        duration_sec: Optional[float],
        is_ceo: bool,
        ceo_info: Optional[Tuple[str, str]],
        origin: str,
        task_label: Optional[str],
        pure_task_id: str = "",
        is_relay: bool = False,
    ) -> None:
        # 即使 run 以 interrupted/failed 结束，若末条回复含显式阻塞标识，也立即穿透上报 CEO
        is_execution_container = not is_ceo and (ceo_info is None or ceo_info[0] != thread_id)
        if self.config.get("blocked_escalation_enabled", True) and is_execution_container and ceo_info is not None:
            msg_row = conn.execute(
                """
                SELECT json_extract(payload_json, '$.text') AS txt
                FROM orchestration_v2_projection_turn_items
                WHERE thread_id = ? AND run_id = ? AND type = 'assistant_message'
                ORDER BY ordinal DESC LIMIT 1
                """,
                (thread_id, run_id),
            ).fetchone()
            raw_txt = msg_row["txt"] if msg_row else None
            blocked = detect_blocked_reply(raw_txt)
            if blocked and blocked["source"] == "explicit_marker":
                if not self._ceo_already_notified_by_subagent(conn, ceo_info[0], thread_id, thread_title, started_ts):
                    self._escalate_blocked_to_ceo(
                        thread_id=thread_id,
                        thread_title=thread_title,
                        project_id=project_id,
                        project_title=project_title,
                        ceo_info=ceo_info,
                        task_label=task_label,
                        blocked_source=blocked["source"],
                        blocked_tag=blocked["tag"],
                        excerpt=blocked["excerpt"],
                        dedupe_seed=f"run:{run_id}",
                    )
                return
        err_row = conn.execute(
            """
            SELECT payload_json
            FROM orchestration_v2_projection_turn_items
            WHERE thread_id = ? AND run_id = ? AND type = 'error'
            ORDER BY ordinal DESC LIMIT 1
            """,
            (thread_id, run_id),
        ).fetchone()
        err_payload = json.loads(err_row["payload_json"]) if err_row and err_row["payload_json"] else None
        cls = classify_error_item(status, err_payload)

        if cls["category"] == "ignore":
            self.append_ledger(
                {
                    "lane": "P2_silent",
                    "event": "provider_recovered_ignored",
                    "project": project_title,
                    "thread_title": thread_title,
                    "run_id": run_id,
                }
            )
            return

        if cls["category"] == "interrupted" and not self.config.get("report_interrupted", False):
            self.append_ledger(
                {
                    "lane": "P2_silent",
                    "event": "manual_interrupted_ignored",
                    "project": project_title,
                    "thread_title": thread_title,
                    "run_id": run_id,
                }
            )
            return

        # 核验该线程是否已经有更新的 run（例如人工刚点了 Retry）
        newer = conn.execute(
            """
            SELECT run_id, status FROM orchestration_v2_projection_runs
            WHERE thread_id = ? AND ordinal > ?
            ORDER BY ordinal DESC LIMIT 1
            """,
            (thread_id, run_ordinal),
        ).fetchone()
        if newer:
            self.logger.info("线程 %s 已有更新轮次 (%s=%s)，跳过旧失败处理", thread_title, newer["run_id"], newer["status"])
            return

        now = self.now_fn()

        # 记录滑窗并检测全局上游/网络断网熔断（5 分钟 ≥3 个不同线程报错）
        self.state["recent_failures"].append(
            {
                "ts": now,
                "thread_id": thread_id,
                "project_title": project_title,
                "thread_title": thread_title,
                "code": cls["code"],
                "message": cls["message"][:140],
            }
        )
        win = float(self.config["global_outage_window_seconds"])
        recent_in_win = [x for x in self.state["recent_failures"] if now - float(x["ts"]) <= win]
        distinct_tids = {x["thread_id"] for x in recent_in_win}
        if len(distinct_tids) >= int(self.config["global_outage_distinct_threads"]):
            self._trip_global_outage(now, recent_in_win)

        in_global_outage = now < float(self.state.get("global_outage_until") or 0.0)

        # 读取单线程重试计数器
        tr_state = self.state["thread_retry_state"].setdefault(
            thread_id,
            {"consecutive_failures": 0, "retry_timestamps": [], "pending_heal_note": None},
        )
        tr_state["consecutive_failures"] = int(tr_state.get("consecutive_failures") or 0) + 1
        tr_state["retry_timestamps"] = [t for t in tr_state.get("retry_timestamps", []) if now - float(t) <= 1800]

        can_auto_retry = (
            is_execution_container
            and cls["category"] == "transient"
            and bool(self.config.get("auto_retry_enabled", True))
            and not in_global_outage
            and project_id not in set(self.config.get("no_auto_retry_project_ids") or [])
            and thread_id not in set(self.config.get("no_auto_retry_thread_ids") or [])
            and tr_state["consecutive_failures"] <= int(self.config["max_auto_retries_per_incident"])
            and len(tr_state["retry_timestamps"]) < int(self.config["max_auto_retries_per_30m"])
        )

        if can_auto_retry:
            cooldown = float(self.config.get("retry_cooldown_seconds", 20))
            self.state["pending_retries"][thread_id] = {
                "due_at": now + cooldown,
                "queued_at": now,
                "thread_id": thread_id,
                "thread_title": thread_title,
                "project_id": project_id,
                "project_title": project_title,
                "run_id": run_id,
                "ordinal": run_ordinal,
                "code": cls["code"],
                "message": cls["message"],
                "diagnosis": cls["diagnosis"],
                "duration": format_duration(duration_sec),
                "is_ceo": is_ceo,
                "ceo_info": list(ceo_info) if ceo_info else None,
                "origin": origin,
                "task_label": task_label,
                "pure_task_id": pure_task_id,
                "is_relay": is_relay,
                "workspace_root": workspace_root,
            }
            if self.config.get("notify_macos_on_heal", True):
                self.notifier.send_macos(
                    title=f"🔧 T3 异常自愈排队 ({int(cooldown)}s 后续跑)",
                    subtitle=f"{project_title} / {thread_title}",
                    message=f"{cls['code']}: {cls['message'][:110]}",
                    sound=False,
                )
            self.append_ledger(
                {
                    "lane": "P0_auto_heal_queued",
                    "project": project_title,
                    "thread_title": thread_title,
                    "run_id": run_id,
                    "code": cls["code"],
                    "message": cls["message"],
                    "due_in_sec": cooldown,
                }
            )
            self.logger.info("P0 瞬态断连入队自愈 (%ss 后续跑): [%s] %s (%s)", cooldown, project_title, thread_title, cls["code"])
            return

        # 走到此处：主控线程 / 非瞬态错误 / 自动续跑后仍失败 / 全局断网熔断期 → 升级 P0 告警（不误当执行容器续跑）
        if not is_execution_container:
            reason_tag = "主控线程不触发自动续跑"
        elif in_global_outage:
            reason_tag = "全局上游熔断期内暂停重试"
        elif cls["category"] == "transient":
            reason_tag = f"自动续跑已达上限 (连续失败 {tr_state['consecutive_failures']} 次)"
        else:
            reason_tag = "不可自动重试错误"
        self._escalate_fatal_failure(
            thread_id=thread_id,
            thread_title=thread_title,
            project_id=project_id,
            project_title=project_title,
            run_id=run_id,
            run_ordinal=run_ordinal,
            duration_str=format_duration(duration_sec),
            cls=cls,
            reason_tag=reason_tag,
            is_ceo=is_ceo,
            ceo_info=ceo_info,
            origin=origin,
            task_label=task_label,
            suppress_direct_alert=in_global_outage,
        )

    def _trip_global_outage(self, now: float, recent_in_win: List[Dict[str, Any]]) -> None:
        cooldown = float(self.config["global_outage_cooldown_seconds"])
        self.state["global_outage_until"] = max(float(self.state.get("global_outage_until") or 0.0), now + cooldown)
        # 清空所有待自动重试队列，防止断网期雪崩重放
        cancelled = len(self.state["pending_retries"])
        self.state["pending_retries"].clear()

        if now - float(self.state.get("last_global_alert_at") or 0.0) < cooldown:
            return

        self.state["last_global_alert_at"] = now
        self.state["stats"]["global_outages_tripped"] += 1

        seen = {}
        for item in recent_in_win:
            seen[item["thread_id"]] = item
        lines = [
            f"🌐🚨 **T3 全局上游/网络异常熔断**（5 分钟内 `{len(seen)}` 个线程连续报错）",
            f"- **熔断保护**：已暂停全局自动续跑 `{int(cooldown // 60)} 分钟`（已撤回 `{cancelled}` 条待发重试），防止断网/代理故障期空转风暴。",
            "- **受影响线程样本**：",
        ]
        for it in list(seen.values())[:6]:
            link = self.thread_link(f"{it['project_title']} / {it['thread_title']}", it["thread_id"])
            lines.append(f"  - {link}：`{it['code']}` — {it['message']}")
        lines.append("- **建议处置**：优先检查本机代理节点连通性/地区出口与 Antigravity 上游状态。")
        md = "\n".join(lines)

        if self.config.get("notify_macos_on_fatal", True):
            self.notifier.send_macos(
                title="🌐🚨 T3 全局上游异常熔断",
                subtitle=f"5分钟内 {len(seen)} 个线程断连，已暂停自动续跑",
                message=list(seen.values())[-1]["message"],
                sound=True,
            )
        if self.config.get("notify_feishu_on_fatal", True):
            self.notifier.send_feishu(md, idempotency_key=f"t3-wd-outage-{int(now // 60)}")

        self.append_ledger({"lane": "P0_global_outage", "affected_threads": len(seen), "cancelled_retries": cancelled})

    def _escalate_fatal_failure(
        self,
        thread_id: str,
        thread_title: str,
        project_id: str,
        project_title: str,
        run_id: str,
        run_ordinal: int,
        duration_str: str,
        cls: Dict[str, Any],
        reason_tag: str,
        is_ceo: bool,
        ceo_info: Optional[Tuple[str, str]],
        origin: str,
        task_label: Optional[str],
        suppress_direct_alert: bool = False,
    ) -> None:
        now = self.now_fn()
        link = self.thread_link(thread_title, thread_id)
        task_str = f"（任务 `{task_label}`）" if task_label else ""

        if not suppress_direct_alert:
            self.state["stats"]["fatal_alerts_sent"] += 1
            if self.config.get("notify_macos_on_fatal", True):
                self.notifier.send_macos(
                    title=f"🚨 T3 线程异常中断：{project_title}",
                    subtitle=f"{thread_title} · {reason_tag}",
                    message=f"[{cls['code']}] {cls['message'][:120]}",
                    sound=True,
                )
            if self.config.get("notify_feishu_on_fatal", True):
                feishu_md = "\n".join(
                    [
                        f"🚨 **T3 执行线程异常告警** · `{project_title}`",
                        f"- **异常线程**：{link}{task_str}",
                        f"- **运行耗时**：`{duration_str}`（第 `{run_ordinal}` 轮）",
                        f"- **错误类型**：`{cls['failure_class']} / {cls['code']}`（{reason_tag}）",
                        f"- **报错原文**：{cls['message']}",
                        f"- **根因诊断**：{cls['diagnosis']}",
                    ]
                )
                self.notifier.send_feishu(feishu_md, idempotency_key=f"t3-wd-fatal-{run_id[-28:]}")

        self.append_ledger(
            {
                "lane": "P0_fatal_escalated",
                "project": project_title,
                "thread_id": thread_id,
                "thread_title": thread_title,
                "run_id": run_id,
                "code": cls["code"],
                "reason": reason_tag,
                "message": cls["message"],
            }
        )

        # 若该故障属于某个有主控的项目且故障线程自身不是主控（且非纯人工闲聊），排入该项目急诊汇流桶上报主控
        if not is_ceo and ceo_info and ceo_info[0] != thread_id and origin in ("mcp_dispatch", "scheduled_task"):
            ceo_tid, ceo_title = ceo_info
            bucket = self.state["project_buckets"].setdefault(
                project_id,
                {
                    "project_id": project_id,
                    "project_title": project_title,
                    "ceo_thread_id": ceo_tid,
                    "ceo_title": ceo_title,
                    "first_at": now,
                    "last_at": now,
                    "next_check_at": now + min(15.0, float(self.config["all_settled_quiet_seconds"])),
                    "urgent": True,
                    "items": [],
                    "failures": [],
                },
            )
            bucket["urgent"] = True
            bucket["last_at"] = now
            bucket["next_check_at"] = now + min(15.0, float(self.config["all_settled_quiet_seconds"]))
            bucket["failures"] = [f for f in bucket["failures"] if f.get("thread_id") != thread_id]
            bucket["failures"].append(
                {
                    "thread_id": thread_id,
                    "thread_title": thread_title,
                    "link": link,
                    "run_id": run_id,
                    "ordinal": run_ordinal,
                    "task_label": task_label,
                    "duration": duration_str,
                    "code": cls["code"],
                    "message": cls["message"],
                    "diagnosis": cls["diagnosis"],
                    "reason_tag": reason_tag,
                }
            )

    def _process_due_retries(self, conn: sqlite3.Connection) -> None:
        now = self.now_fn()
        in_global_outage = now < float(self.state.get("global_outage_until") or 0.0)
        due_tids = [tid for tid, item in self.state["pending_retries"].items() if now >= float(item["due_at"])]

        for tid in due_tids:
            item = self.state["pending_retries"].pop(tid)
            if in_global_outage:
                continue
            if item.get("is_ceo") or is_ceo_title(item.get("thread_title")):
                self.logger.info("安全门禁：跳过主控线程待续跑项 (%s)", item.get("thread_title"))
                continue

            # 发送前最后一道本地真值锁：必须仍处于同一条 failed run！
            latest = conn.execute(
                """
                SELECT run_id, ordinal, status
                FROM orchestration_v2_projection_runs
                WHERE thread_id = ?
                ORDER BY ordinal DESC LIMIT 1
                """,
                (tid,),
            ).fetchone()
            if not latest or str(latest["run_id"]) != item["run_id"] or str(latest["status"]) != "failed":
                self.logger.info("自动续跑前复核发现状态已改变 (%s)，安全放弃续跑", item["thread_title"])
                continue

            batch_id = f"retry-{hashlib.sha1((tid + ':' + item['run_id']).encode('utf-8')).hexdigest()[:16]}"
            retry_msg = (
                f"[t3-watchdog 自动续跑 | {batch_id}] 上一轮运行因 Provider 超时中断（ordinal:{item['ordinal']}）。"
                "请先检查当前工作区已完成状态，从中断处继续完成剩余任务。"
            )
            payload_obj = {
                "target_thread_id": tid,
                "target_thread_title": item["thread_title"],
                "expected_failed_run_id": item["run_id"],
                "retry_request_id": batch_id,
                "retry_message": retry_msg,
            }
            ok, detail = self.notifier.post_webhook(
                action="auto_retry",
                batch_id=batch_id,
                coalesce_key=f"retry:{tid}",
                payload_obj=payload_obj,
            )

            tr_state = self.state["thread_retry_state"].setdefault(
                tid,
                {"consecutive_failures": 1, "retry_timestamps": [], "pending_heal_note": None},
            )
            tr_state["retry_timestamps"].append(now)
            tr_state["pending_heal_note"] = f"中途遇 `{item['code']}` 断连，已由中间服务区自动唤醒续跑自愈 1 次"
            if item.get("task_label"):
                tr_state["pending_task_label"] = item["task_label"]
            if item.get("pure_task_id"):
                tr_state["pending_task_id"] = item["pure_task_id"]
            if item.get("is_relay"):
                tr_state["pending_is_relay"] = True

            if ok:
                self.state["stats"]["auto_retries_sent"] += 1
                self.append_ledger(
                    {
                        "lane": "P0_auto_heal_dispatched",
                        "project": item["project_title"],
                        "thread_title": item["thread_title"],
                        "run_id": item["run_id"],
                        "batch_id": batch_id,
                    }
                )
                self.logger.info("已派发自动续跑 Webhook: [%s] %s (%s)", item["project_title"], item["thread_title"], batch_id)
            else:
                self.logger.warning("自动续跑 Webhook 投递暂败 (%s)，转入离线重试队列", detail)
                self._enqueue_webhook_retry(
                    "auto_retry",
                    batch_id,
                    f"retry:{tid}",
                    payload_obj,
                    ttl_sec=int(self.config.get("offline_retry_ttl_auto_retry_seconds", 3600)),
                )

    def _process_project_buckets(self, conn: sqlite3.Connection) -> None:
        now = self.now_fn()
        quiet_sec = float(self.config["all_settled_quiet_seconds"])
        max_wait_sec = float(self.config["max_batch_wait_seconds"])

        for project_id in list(self.state["project_buckets"].keys()):
            bucket = self.state["project_buckets"][project_id]
            ceo_tid = bucket["ceo_thread_id"]

            # 1. 检查目标 CEO 是否正在 running/queued（绝不在主控忙时插嘴）
            ceo_active = conn.execute(
                """
                SELECT 1 FROM orchestration_v2_projection_runs
                WHERE thread_id = ? AND status IN ('running', 'queued')
                LIMIT 1
                """,
                (ceo_tid,),
            ).fetchone()
            if ceo_active:
                bucket["next_check_at"] = now + 15.0
                continue

            # 2. 检查该项目下仍有几条非主控、非秘书的活跃业务线程正在运行
            running_rows = conn.execute(
                """
                SELECT DISTINCT t.thread_id, t.title
                FROM orchestration_v2_projection_runs r
                JOIN orchestration_v2_projection_threads t ON t.thread_id = r.thread_id
                WHERE t.project_id = ?
                  AND t.deleted_at IS NULL AND t.archived_at IS NULL
                  AND r.status IN ('running', 'queued')
                  AND t.thread_id != ?
                """,
                (project_id, ceo_tid),
            ).fetchall()
            still_running = [
                (str(r["thread_id"]), str(r["title"]))
                for r in running_rows
                if str(r["thread_id"]) != (self.hub_thread_id or "") and not is_ceo_title(r["title"])
            ]

            is_urgent = bool(bucket.get("urgent"))
            if is_urgent:
                # P0 急诊故障给 15s 微合并窗（同项目多专线同时断连合并成 1 张单子）
                due_at = float(bucket["last_at"]) + min(15.0, quiet_sec)
                should_flush = now >= due_at
            elif len(still_running) == 0:
                due_at = float(bucket["last_at"]) + quiet_sec
                should_flush = now >= due_at
            else:
                due_at = float(bucket["first_at"]) + max_wait_sec
                should_flush = now >= due_at

            if not should_flush:
                bucket["next_check_at"] = max(now + 1.0, due_at)
                continue

            # 2.4 静默过滤闸二次兜底：若为非异常桶且开启仅接力唤醒，剔除升级前遗留的非 relay 条目
            if not is_urgent and bool(self.config.get("relay_only_completion_wakeup", True)):
                relay_items = [it for it in (bucket.get("items") or []) if it.get("is_relay")]
                if not relay_items:
                    self.append_ledger(
                        {
                            "lane": "P2_silent_completed",
                            "event": "legacy_non_relay_bucket_silenced",
                            "project": bucket["project_title"],
                            "completed_count": len(bucket.get("items") or []),
                        }
                    )
                    self.logger.info("静默过滤闸：丢弃非显式接力旧汇流桶 [%s]，不唤醒主控", bucket["project_title"])
                    self.state["project_buckets"].pop(project_id, None)
                    continue
                bucket["items"] = relay_items

            # 2.5 若为非异常接力桶，派发前再次核查项目主动推进开关（防止等待 90s 期间主人已关闭开关）
            if not is_urgent:
                bucket_root = bucket.get("workspace_root")
                if not bucket_root:
                    prow = conn.execute(
                        "SELECT workspace_root FROM projection_projects WHERE project_id = ?",
                        (project_id,),
                    ).fetchone()
                    bucket_root = str(prow["workspace_root"]) if prow and prow["workspace_root"] else None
                if not self.is_project_proactive_enabled(bucket_root):
                    self.state["stats"]["proactive_suppressed_relays"] = int(
                        self.state["stats"].get("proactive_suppressed_relays") or 0
                    ) + 1
                    self.append_ledger(
                        {
                            "lane": "P2_proactive_suppressed",
                            "event": "relay_bucket_suppressed_proactive_disabled",
                            "project": bucket["project_title"],
                            "completed_count": len(bucket["items"]),
                            "items": [it["thread_title"] for it in bucket["items"]],
                        }
                    )
                    self.logger.info("派发前核查发现项目 [%s] proactive_enabled=false，静默取消非异常接力简报", bucket["project_title"])
                    self.state["project_buckets"].pop(project_id, None)
                    continue

            # 3. 无人值守防无限自嗨接力上限检查（仅限制纯 P1 正常完结自动唤醒，P0 故障告警不受限）
            relay_info = self.state["project_relays"].get(project_id) or {"count": 0, "window_started_at": now}
            if now - float(relay_info["window_started_at"]) > float(self.config["ceo_relay_window_seconds"]):
                relay_info = {"count": 0, "window_started_at": now}

            if not is_urgent and int(relay_info["count"]) >= int(self.config["max_consecutive_ceo_relays"]):
                self.logger.warning("项目 [%s] 已达连续自动唤醒主控上限 (%d)，本批转静默台账等待定时脉冲或主人指令", bucket["project_title"], relay_info["count"])
                self.append_ledger(
                    {
                        "lane": "P2_relay_cap_deferred",
                        "project": bucket["project_title"],
                        "completed_count": len(bucket["items"]),
                        "items": [it["thread_title"] for it in bucket["items"]],
                    }
                )
                self.state["project_buckets"].pop(project_id, None)
                continue

            # 4. 组装高密度《中间服务区 · 异常升级/显式接力简报》并派发
            trigger_reason = "error_exhausted" if is_urgent else "relay_complete"
            brief_md = self._render_ceo_brief(bucket, still_running, int(relay_info["count"]) + 1)
            raw_key = f"{project_id}:{int(bucket['first_at'])}:{len(bucket['items'])}:{len(bucket['failures'])}"
            batch_id = "brief-" + hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:16]
            payload_obj = {
                "project_id": project_id,
                "project_title": bucket["project_title"],
                "ceo_thread_id": ceo_tid,
                "brief_request_id": batch_id,
                "trigger_reason": trigger_reason,
                "brief_markdown": brief_md,
            }
            ok, detail = self.notifier.post_webhook(
                action="deliver_brief",
                batch_id=batch_id,
                coalesce_key=f"brief:{project_id}",
                payload_obj=payload_obj,
            )

            self.state["project_buckets"].pop(project_id, None)
            if not is_urgent:
                relay_info["count"] = int(relay_info["count"]) + 1
                self.state["project_relays"][project_id] = relay_info

            if ok:
                self.state["stats"]["ceo_briefs_sent"] += 1
                self.append_ledger(
                    {
                        "lane": "P1_brief_dispatched",
                        "project": bucket["project_title"],
                        "ceo_thread_id": ceo_tid,
                        "batch_id": batch_id,
                        "trigger_reason": trigger_reason,
                        "completed_count": len(bucket["items"]),
                        "failure_count": len(bucket["failures"]),
                    }
                )
                self.logger.info("已向 [%s] 主控呈报汇流简报 (%s, %s)", bucket["project_title"], batch_id, trigger_reason)
            else:
                self.logger.warning("主控简报 Webhook 投递暂败 (%s)，转入离线重试队列", detail)
                self._enqueue_webhook_retry(
                    "deliver_brief",
                    batch_id,
                    f"brief:{project_id}",
                    payload_obj,
                    ttl_sec=int(self.config.get("offline_retry_ttl_brief_seconds", 7200)),
                )

    def _render_ceo_brief(
        self,
        bucket: Dict[str, Any],
        still_running: List[Tuple[str, str]],
        relay_step: int,
    ) -> str:
        items = bucket.get("items") or []
        failures = bucket.get("failures") or []
        max_relays = int(self.config["max_consecutive_ceo_relays"])
        header_tag = "🚨 异常升级与阶段汇流简报" if failures else "📬 显式接力阶段简报（relay）"

        lines = [
            f"【中间服务区 · {header_tag}】（项目：`{bucket['project_title']}`｜自动接力棒次：`{relay_step}/{max_relays}`）",
            "",
        ]
        if failures:
            lines.append(f"### 1. 需主控处置的异常容器（{len(failures)} 条）")
            for f in failures:
                t_tag = f"（`{f['task_label']}`）" if f.get("task_label") else ""
                lines.append(
                    f"- {f['link']}{t_tag}：运行 `{f['duration']}` 后中断｜`{f['code']}`（{f['reason_tag']}）\n"
                    f"  - 报错：`{f['message']}`\n"
                    f"  - 诊断：{f['diagnosis']}"
                )
            lines.append("")

        if items:
            sec_no = "2" if failures else "1"
            lines.append(f"### {sec_no}. 已完结收口容器（{len(items)} 条）")
            for it in items:
                t_tag = f"（`{it['task_label']}`）" if it.get("task_label") else ""
                heal_str = f"｜🔧 *{it['heal_note']}*" if it.get("heal_note") else ""
                lines.append(
                    f"- {it['link']}{t_tag}：耗时 `{it['duration']}`{heal_str}\n"
                    f"  - 交付摘要：{it['digest']}"
                )
            lines.append("")

        if still_running:
            lines.append("### 附：当前仍在运行中的并行容器（请勿打断）")
            for r_tid, r_title in still_running[:8]:
                lines.append(f"- {self.thread_link(r_title, r_tid)}（`running`）")
            lines.append("")

        lines.append(
            "> **主控调度提示**：请遵守主控只调度不自执行硬门禁；若本阶段目标已全部达成，简短归档收口即可（无需额外派发空任务）；若有下一棒串行任务或异常切换方案，请按容器巡检规程续派。"
        )
        return "\n".join(lines)

    def _enqueue_webhook_retry(
        self,
        action: str,
        batch_id: str,
        coalesce_key: str,
        payload_obj: Dict[str, Any],
        ttl_sec: int,
    ) -> None:
        now = self.now_fn()
        self.state["webhook_retry_queue"].append(
            {
                "created_at": now,
                "due_at": now + 15.0,
                "attempts": 1,
                "expires_at": now + float(ttl_sec),
                "action": action,
                "batch_id": batch_id,
                "coalesce_key": coalesce_key,
                "payload_obj": payload_obj,
            }
        )

    def _process_webhook_retry_queue(self, conn: sqlite3.Connection) -> None:
        now = self.now_fn()
        remaining = []
        backoff_schedule = (15.0, 45.0, 90.0, 180.0, 300.0, 600.0)
        for entry in self.state["webhook_retry_queue"]:
            attempts = int(entry.get("attempts") or 1)
            created_at = float(entry.get("created_at") or (float(entry["expires_at"]) - 1200.0))
            expired = now > float(entry["expires_at"])
            # 休眠唤醒宽限：若笔记本休眠导致一次重试都未跑过就越过 expires_at（且未超 6h），唤醒后给 1 次最后投递机会
            post_sleep_grace = expired and attempts == 1 and (now - created_at) <= 21600.0
            if expired and not post_sleep_grace:
                self.logger.warning("离线 Webhook 超过有效期已丢弃: %s", entry["batch_id"])
                continue
            if not post_sleep_grace and now < float(entry["due_at"]):
                remaining.append(entry)
                continue

            # 若 goal_propulsion 已关闭，直接丢弃离线队列中残留的目标自推进通知
            if (
                not self.config.get("goal_propulsion_enabled", False)
                and entry.get("action") == "deliver_brief"
                and isinstance(entry.get("payload_obj"), dict)
                and entry["payload_obj"].get("trigger_reason") == "goal_propulsion"
            ):
                self.logger.info("目标自推进已关闭，丢弃离线残留 goal_propulsion: %s", entry["batch_id"])
                continue

            # 若是 auto_retry，重发前再次核实本地 SQLite 状态仍为同一条 failed run
            if entry["action"] == "auto_retry":
                p = entry["payload_obj"]
                latest = conn.execute(
                    "SELECT run_id, status FROM orchestration_v2_projection_runs WHERE thread_id = ? ORDER BY ordinal DESC LIMIT 1",
                    (p["target_thread_id"],),
                ).fetchone()
                if not latest or str(latest["run_id"]) != p["expected_failed_run_id"] or str(latest["status"]) != "failed":
                    continue

            ok, _ = self.notifier.post_webhook(
                action=entry["action"],
                batch_id=entry["batch_id"],
                coalesce_key=entry["coalesce_key"],
                payload_obj=entry["payload_obj"],
            )
            if ok:
                self.logger.info("离线队列重投 Webhook 成功: %s%s", entry["batch_id"], " (休眠唤醒宽限)" if post_sleep_grace else "")
            elif not post_sleep_grace and attempts < len(backoff_schedule):
                entry["attempts"] = attempts + 1
                entry["due_at"] = now + backoff_schedule[min(attempts, len(backoff_schedule) - 1)]
                remaining.append(entry)
        self.state["webhook_retry_queue"] = remaining

    def next_wakeup_timeout(self) -> Optional[float]:
        """
        计算下一次需要主动推进内部冷却/汇流桶的精确秒数。
        当没有任何待发队列与待汇流桶时返回 None —— 此时 kqueue 完全阻塞休眠（严格 0 轮询）！
        """
        now = self.now_fn()
        deadlines: List[float] = []

        for item in self.state["pending_retries"].values():
            deadlines.append(float(item["due_at"]))

        quiet_sec = float(self.config["all_settled_quiet_seconds"])
        for bucket in self.state["project_buckets"].values():
            wait = min(15.0, quiet_sec) if bucket.get("urgent") else quiet_sec
            due = float(bucket.get("next_check_at") or (float(bucket["last_at"]) + wait))
            deadlines.append(due)

        for prop in (self.state.get("pending_propulsion") or {}).values():
            deadlines.append(float(prop["due_at"]))

        for entry in self.state["webhook_retry_queue"]:
            deadlines.append(float(entry["due_at"]))

        if not deadlines:
            return None
        nearest = min(deadlines)
        return max(1.0, min(60.0, nearest - now + 0.2))


def run_kqueue_daemon(engine: T3WatchdogEngine) -> None:
    """基于 macOS 原生 select.kqueue 的零轮询事件循环。"""
    logger = engine.logger
    stop_flag = {"stop": False}

    def handle_sig(signum: int, _frame: Any) -> None:
        logger.info("收到退出信号 (%d)，正在保存状态并安全退出...", signum)
        stop_flag["stop"] = True

    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)

    engine.ensure_cursor_initialized()
    kq = select.kqueue()
    watched_fds: Dict[str, Tuple[int, int]] = {}  # label -> (fd, st_ino)

    vnode_fflags = (
        select.KQ_NOTE_WRITE
        | select.KQ_NOTE_EXTEND
        | select.KQ_NOTE_ATTRIB
        | select.KQ_NOTE_DELETE
        | select.KQ_NOTE_RENAME
    )
    open_flag = getattr(os, "O_EVTONLY", os.O_RDONLY)

    def sync_watches() -> None:
        targets = {
            "userdata_dir": engine.userdata_dir,
            "wal": engine.wal_path,
            "db": engine.db_path,
        }
        for label, path in targets.items():
            if not path.exists():
                if label in watched_fds:
                    old_fd, _ = watched_fds.pop(label)
                    try:
                        os.close(old_fd)
                    except OSError:
                        pass
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            cur = watched_fds.get(label)
            if cur and cur[1] == st.st_ino:
                continue
            if cur:
                try:
                    os.close(cur[0])
                except OSError:
                    pass
                watched_fds.pop(label, None)
            try:
                fd = os.open(str(path), open_flag)
                kev = select.kevent(
                    fd,
                    filter=select.KQ_FILTER_VNODE,
                    flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                    fflags=vnode_fflags,
                )
                kq.control([kev], 0, 0)
                watched_fds[label] = (fd, st.st_ino)
                logger.info("kqueue 已挂载监听 [%s]: %s (inode=%d)", label, path, st.st_ino)
            except OSError as exc:
                logger.warning("挂载 kqueue 失败 [%s]: %s", path, exc)

    sync_watches()
    engine.export_dashboard(force=True)
    debounce_sec = max(0.05, float(engine.config.get("debounce_ms", 500)) / 1000.0)
    logger.info("t3-watchdog 守护进程已就绪（零轮询 kqueue 模式，debounce=%.2fs）", debounce_sec)

    try:
        while not stop_flag["stop"]:
            sync_watches()
            timeout = engine.next_wakeup_timeout()
            try:
                events = kq.control(None, 8, timeout)
            except InterruptedError:
                continue

            if stop_flag["stop"]:
                break

            if events:
                # 去抖合并：吸收同一事务周期内的高频连续 WAL 帧写入
                time.sleep(debounce_sec)
                try:
                    kq.control(None, 32, 0)
                except Exception:
                    pass
                for ev in events:
                    if ev.fflags & (select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME):
                        sync_watches()

            try:
                engine.poll_once()
            except Exception as exc:
                logger.exception("增量扫描处理异常: %s", exc)
                time.sleep(2.0)
    finally:
        for _, (fd, _) in list(watched_fds.items()):
            try:
                os.close(fd)
            except OSError:
                pass
        kq.close()
        engine.save_state()
        logger.info("t3-watchdog 已干净退出。")


def load_config(config_path: Optional[str]) -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    candidates = []
    if config_path:
        candidates.append(Path(os.path.expanduser(config_path)))
    else:
        candidates.append(Path(os.path.expanduser("~/.t3-watchdog/config.json")))
    for p in candidates:
        if p.is_file():
            user_cfg = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
            break
    return cfg


def main() -> int:
    parser = argparse.ArgumentParser(description="T3 Code 零轮询异常自愈与阶段汇流守护进程")
    parser.add_argument("--config", help="配置文件路径（默认 ~/.t3-watchdog/config.json）")
    parser.add_argument("--daemon", action="store_true", help="以 kqueue 零轮询常驻守护模式运行")
    parser.add_argument("--once", action="store_true", help="单次增量扫描并推进到期队列后退出")
    parser.add_argument("--status", action="store_true", help="输出当前游标、待汇流桶与统计状态 JSON")
    parser.add_argument("--ping-hub", action="store_true", help="向 T3 全局收发秘书发送一次验签 noop_ping 自检")
    parser.add_argument("--test-macos-notify", action="store_true", help="测试本地 macOS 系统弹窗通知")
    parser.add_argument("--export-dashboard", action="store_true", help="立即导出最新实时 HTML 看板与 live-snapshot.js")
    parser.add_argument("--backfill-deliverables", action="store_true", help="只读扫描近期完结执行容器并回填 ~/.t3/recent-deliverables.json")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    cfg = load_config(args.config)
    engine = T3WatchdogEngine(cfg)

    if args.status:
        creds = engine.notifier.load_webhook_credentials()
        summary = {
            "last_sequence": engine.state.get("last_sequence"),
            "hub_thread_id": engine.hub_thread_id,
            "webhook_configured": creds is not None,
            "auto_retry_enabled": engine.config.get("auto_retry_enabled"),
            "completion_staging_enabled": engine.config.get("completion_staging_enabled"),
            "relay_only_completion_wakeup": engine.config.get("relay_only_completion_wakeup"),
            "blocked_escalation_enabled": engine.config.get("blocked_escalation_enabled"),
            "goal_propulsion_enabled": engine.config.get("goal_propulsion_enabled"),
            "deliverables_path": str(engine.deliverables_path),
            "proactive_controls_path": str(engine.proactive_controls_path),
            "pending_retries_count": len(engine.state.get("pending_retries") or {}),
            "pending_propulsion_count": len(engine.state.get("pending_propulsion") or {}),
            "active_project_buckets": {
                k: {
                    "project_title": v.get("project_title"),
                    "completed_items": len(v.get("items") or []),
                    "failures": len(v.get("failures") or []),
                    "urgent": v.get("urgent"),
                }
                for k, v in (engine.state.get("project_buckets") or {}).items()
            },
            "global_outage_active": time.time() < float(engine.state.get("global_outage_until") or 0),
            "stats": engine.state.get("stats"),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    if args.test_macos_notify:
        ok = engine.notifier.send_macos(
            "🏛️ T3 中间服务区已就绪",
            "kqueue 零轮询异常自愈 + 完结汇流",
            "本地通知通道自检通过。",
            sound=False,
        )
        print(json.dumps({"macos_notify_ok": ok}))
        return 0 if ok else 1

    if args.ping_hub:
        batch_id = f"cli-ping-{int(time.time())}"
        ok, detail = engine.notifier.post_webhook(
            action="noop_ping",
            batch_id=batch_id,
            coalesce_key="cli-ping",
            payload_obj={"ping_at": int(time.time())},
        )
        print(json.dumps({"ping_ok": ok, "batch_id": batch_id, "detail": detail}, ensure_ascii=False))
        return 0 if ok else 1

    if args.export_dashboard:
        engine.ensure_cursor_initialized()
        p = engine.export_dashboard(force=True)
        print(json.dumps({"dashboard_html": str(p), "live_snapshot_js": str(engine.runtime_dir / "live-snapshot.js")}, ensure_ascii=False))
        return 0 if p else 1

    if args.backfill_deliverables:
        res = engine.backfill_recent_deliverables()
        print(json.dumps({"deliverables_path": str(engine.deliverables_path), **res}, ensure_ascii=False))
        return 0

    if args.once:
        res = engine.poll_once()
        print(json.dumps(res, ensure_ascii=False))
        return 0

    run_kqueue_daemon(engine)
    return 0


if __name__ == "__main__":
    sys.exit(main())
