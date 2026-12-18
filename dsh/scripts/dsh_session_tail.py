#!/usr/bin/env python3
"""Read the tail of a local DeepSeek Harness session transcript (read-only).

`session_status` only returns session metadata. A DSH main control can use
this helper to read the recent user/assistant messages of an execution session
from its local JSONL transcript (`.jsonl.zstd` or plain `.jsonl`).

Usage:
  python3 dsh_session_tail.py session-<id> --limit 10 --role assistant
  python3 dsh_session_tail.py <full-session-id> --json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections import deque
from datetime import datetime
from pathlib import Path


def _dsh_home():
    return Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh")).expanduser()


def _find_log(session_id):
    base = _dsh_home() / "sessions"
    patterns = [
        f"*/{session_id}/session.v4.jsonl.zstd",
        f"*/{session_id}/session.v4.jsonl",
        f"*/*{session_id}*/session.v4.jsonl.zstd",
        f"*/*{session_id}*/session.v4.jsonl",
    ]
    for pattern in patterns:
        for candidate in base.glob(pattern):
            if candidate.is_file():
                return candidate
    return None


def _lines(path):
    """Yield lines from a plain or zstd transcript."""
    if path.suffix != ".zstd":
        with path.open(encoding="utf-8", errors="replace") as fh:
            yield from fh
        return
    zstd = shutil.which("zstd")
    if not zstd:
        raise RuntimeError("需要 zstd 命令来读取 session.v4.jsonl.zstd")
    proc = subprocess.Popen(
        [zstd, "-dc", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    try:
        yield from proc.stdout
        stderr = proc.stderr.read() if proc.stderr is not None else ""
    finally:
        rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"zstd -dc failed ({rc}): {stderr.strip()}")


def _extract_text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    chunks = []
    for block in content:
        if isinstance(block, str):
            chunks.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                chunks.append(text)
    return "\n".join(chunks)


def _message_from_event(event):
    kind = event.get("type")
    data = event.get("data")
    if not isinstance(data, dict):
        return None
    if kind == "user/message":
        role = "user"
        text = _extract_text(data.get("content"))
    elif kind == "assistant/message":
        role = "assistant"
        message = data.get("message")
        if not isinstance(message, dict):
            return None
        text = _extract_text(message.get("content"))
    else:
        return None
    text = text.strip()
    if not text:
        return None
    return {
        "role": role,
        "time": _format_time(event.get("time")),
        "seq": event.get("seq"),
        "text": text,
    }


def _format_time(ms):
    if not isinstance(ms, (int, float)):
        return ""
    return datetime.fromtimestamp(ms / 1000).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读读取 DSH 会话最近消息（帮我方主控看真数）")
    parser.add_argument("session", help="完整会话 id，例如 session-xxxxxxxx-...")
    parser.add_argument("--limit", type=int, default=10, help="最多显示最后 N 条文本消息，默认 10")
    parser.add_argument("--max-chars", type=int, default=1200, help="每条消息最多打印字符数，默认 1200；<=0 不截断")
    parser.add_argument("--role", choices=("all", "user", "assistant"), default="all")
    parser.add_argument("--json", action="store_true", help="输出 JSON 而不是可读文本")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit 必须 >= 1")

    path = _find_log(args.session)
    if path is None:
        print(f"未找到 DSH 会话日志: {_dsh_home() / 'sessions'}/*/{args.session}/session.v4.jsonl.zstd", file=sys.stderr)
        return 2

    messages = deque(maxlen=args.limit)
    title = ""
    bad = 0
    try:
        for line in _lines(path):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            if event.get("type") == "session/title":
                t = (event.get("data") or {}).get("title")
                if isinstance(t, str) and t.strip():
                    title = t
            message = _message_from_event(event)
            if message and (args.role == "all" or message["role"] == args.role):
                messages.append(message)
    except (OSError, RuntimeError) as exc:
        print(f"无法读取会话日志 {path}: {exc}", file=sys.stderr)
        return 2

    shown = list(messages)
    for message in shown:
        if args.max_chars > 0 and len(message["text"]) > args.max_chars:
            message["text"] = message["text"][: args.max_chars] + f"\n… [已截断，原长 {len(message['text'])} 字符]"

    if args.json:
        print(
            json.dumps(
                {
                    "session": args.session,
                    "title": title,
                    "log": str(path),
                    "bad_lines": bad,
                    "messages": shown,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"DSH session: {args.session}")
        if title:
            print(f"title: {title}")
        print(f"log: {path}")
        if bad:
            print(f"bad_lines: {bad}")
        print("")
        for message in shown:
            print(f"--- {message['time']} {message['role']} seq={message['seq']} ---")
            print(message["text"])
            print("")
    return 0


if __name__ == "__main__":
    sys.exit(main())
