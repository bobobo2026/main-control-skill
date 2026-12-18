#!/usr/bin/env python3
"""Read-only closure gate for 大衍 3.0 business ledgers.

Validates `ops/ceo/task-board.json` and/or
`ops/ceo/outcome-scorecard.json` and exits:

  0  gate passes
  1  gate is blocked (missing evidence / dependency / independent verification)
  2  the input cannot be read or parsed

The gate only checks structure and the evidence references you recorded. It
does not execute tests or prove that business numbers are true; the main
control still needs to review the cited first-hand evidence / Fresh Eyes result.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from urllib.parse import urlparse

TASK_STATUSES = ("todo", "in_progress", "blocked", "review", "done", "cancelled")
ACTIVE_STATUSES = ("in_progress", "review", "done")
EVIDENCE_KINDS = ("artifact", "test", "review", "external", "note")
DIRECTIONS = ("increase", "decrease", "zero")
VERDICTS = ("pass", "fail")


def _text(value):
    return isinstance(value, str) and value.strip() != ""


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _error(errors, code, message, scope, item_id=None):
    entry = {"scope": scope, "code": code, "message": message}
    if item_id:
        entry["id"] = item_id
    errors.append(entry)


def _evidence_error(errors, scope, item_id, evidence):
    if not isinstance(evidence, list) or len(evidence) == 0:
        _error(errors, "missing_evidence", "至少需要一条可核验的 evidence", scope, item_id)
        return
    usable = 0
    for index, item in enumerate(evidence):
        if not isinstance(item, dict):
            _error(errors, "invalid_evidence", f"evidence[{index}] 必须是对象", scope, item_id)
            continue
        kind = item.get("kind")
        ref = item.get("ref")
        if kind not in EVIDENCE_KINDS:
            _error(errors, "invalid_evidence_kind", f"evidence[{index}].kind 必须是 {EVIDENCE_KINDS}", scope, item_id)
        if not _text(ref):
            _error(errors, "missing_evidence_ref", f"evidence[{index}].ref 不能为空", scope, item_id)
        if kind != "note":
            usable += 1
        if kind == "review":
            if not _text(item.get("verdict")):
                _error(errors, "missing_review_verdict", f"evidence[{index}] 为 review，需写 verdict", scope, item_id)
            if not _text(item.get("verified_by")):
                _error(errors, "missing_review_verifier", f"evidence[{index}] 为 review，需写 verified_by", scope, item_id)
    if usable == 0:
        _error(errors, "evidence_only_note", "note 只能补充说明，不能单独作为验收证据", scope, item_id)


def validate_task_board(board, project_root=None):
    errors = []
    warnings = []
    if not isinstance(board, dict):
        _error(errors, "invalid_board", "task-board 顶层必须是对象", "board")
        return errors, warnings, {}
    for key in ("schema_version", "project", "updated_at"):
        if not _text(board.get(key)):
            _error(errors, "missing_board_field", f"task-board 缺少 {key}", "board")
    tasks = board.get("tasks")
    if not isinstance(tasks, list):
        _error(errors, "missing_tasks", "task-board.tasks 必须是数组", "board")
        return errors, warnings, {}

    by_id = {}
    for index, task in enumerate(tasks):
        if not isinstance(task, dict):
            _error(errors, "invalid_task", f"tasks[{index}] 必须是对象", "board")
            continue
        task_id = task.get("id")
        if not _text(task_id):
            _error(errors, "missing_task_id", f"tasks[{index}] 缺少 id", "board")
            continue
        if task_id in by_id:
            _error(errors, "duplicate_task_id", "id 重复", "board", task_id)
        else:
            by_id[task_id] = task

    root = Path(project_root).expanduser().resolve() if project_root else None
    for task_id, task in by_id.items():
        status = task.get("status")
        if status not in TASK_STATUSES:
            _error(errors, "invalid_status", f"status 必须是 {TASK_STATUSES}", "board", task_id)
        if not _text(task.get("title")):
            _error(errors, "missing_title", "title 不能为空", "board", task_id)

        depends = task.get("depends_on", [])
        if not isinstance(depends, list):
            _error(errors, "invalid_depends_on", "depends_on 必须是数组", "board", task_id)
            depends = []
        for dependency in depends:
            if not _text(dependency) or dependency not in by_id:
                _error(errors, "unknown_dependency", f"depends_on 指向不存在的任务: {dependency!r}", "board", task_id)

        if status not in ("todo", "cancelled"):
            if not _text(task.get("owner")):
                _error(errors, "missing_owner", "已派发任务必须有 owner", "board", task_id)
            acceptance = task.get("acceptance")
            if not isinstance(acceptance, list) or not acceptance or any(not _text(x) for x in acceptance):
                _error(errors, "missing_acceptance", "已派发任务必须有非空 acceptance 数组", "board", task_id)

        if status == "blocked" and not _text(task.get("blocked_reason")):
            _error(errors, "missing_blocked_reason", "blocked 任务必须写 blocked_reason", "board", task_id)

        if status in ("review", "done"):
            _evidence_error(errors, "board", task_id, task.get("evidence"))
            verification = task.get("verification")
            if not isinstance(verification, dict):
                _error(errors, "missing_verification", "review/done 必须有 verification 对象", "board", task_id)
            else:
                if verification.get("verdict") not in VERDICTS:
                    _error(errors, "missing_verification_verdict", "verification.verdict 必须是 pass/fail", "board", task_id)
                if not _text(verification.get("verified_by")):
                    _error(errors, "missing_verifier", "verification.verified_by 不能为空", "board", task_id)
                if not _text(verification.get("verified_at")):
                    _error(errors, "missing_verified_at", "verification.verified_at 不能为空", "board", task_id)
                owner = (task.get("owner") or "").strip()
                verifier = (verification.get("verified_by") or "").strip()
                if owner and verifier and owner == verifier:
                    _error(errors, "self_verification", "执行者不能自己当独立验真者 (owner == verified_by)", "board", task_id)
                if verification.get("verdict") == "fail":
                    _error(errors, "verification_failed", "verification.verdict = fail，任务不能进入 done", "board", task_id)

            if root is not None:
                for index, item in enumerate(task.get("evidence") or []):
                    if not isinstance(item, dict) or item.get("kind") != "artifact":
                        continue
                    ref = item.get("ref")
                    if not _text(ref) or urlparse(ref).scheme in ("http", "https"):
                        continue
                    artifact = Path(ref)
                    if not artifact.is_absolute():
                        artifact = root / artifact
                    if not artifact.exists():
                        _error(errors, "artifact_not_found", f"artifact 不存在: {artifact}", "board", task_id)

        if status in ACTIVE_STATUSES:
            for dependency in depends:
                target = by_id.get(dependency)
                if target is not None and target.get("status") != "done":
                    _error(errors, "dependency_not_done", f"依赖 {dependency} 尚未 done", "board", task_id)

    visiting, visited = set(), set()

    def visit(task_id):
        if task_id in visiting:
            _error(errors, "dependency_cycle", f"depends_on 存在循环: {task_id}", "board", task_id)
            return
        if task_id in visited:
            return
        visiting.add(task_id)
        for dependency in by_id[task_id].get("depends_on") or []:
            if isinstance(dependency, str) and dependency in by_id:
                visit(dependency)
        visiting.discard(task_id)
        visited.add(task_id)

    for task_id in by_id:
        visit(task_id)

    summary = {"tasks": len(by_id), "by_status": {}}
    for status in TASK_STATUSES:
        summary["by_status"][status] = sum(1 for t in by_id.values() if t.get("status") == status)
    return errors, warnings, summary


def validate_outcome_scorecard(scorecard):
    errors = []
    warnings = []
    outcomes = []
    if not isinstance(scorecard, dict):
        _error(errors, "invalid_scorecard", "outcome-scorecard 顶层必须是对象", "scorecard")
        return errors, warnings, outcomes
    for key in ("schema_version", "project", "as_of"):
        if not _text(scorecard.get(key)):
            _error(errors, "missing_scorecard_field", f"outcome-scorecard 缺少 {key}", "scorecard")
    raw = scorecard.get("outcomes")
    if not isinstance(raw, list) or len(raw) == 0:
        _error(errors, "missing_outcomes", "outcomes 必须是非空数组", "scorecard")
        return errors, warnings, outcomes

    seen = set()
    for index, outcome in enumerate(raw):
        if not isinstance(outcome, dict):
            _error(errors, "invalid_outcome", f"outcomes[{index}] 必须是对象", "scorecard")
            continue
        item_id = outcome.get("id")
        if not _text(item_id):
            _error(errors, "missing_outcome_id", f"outcomes[{index}] 缺少 id", "scorecard")
        elif item_id in seen:
            _error(errors, "duplicate_outcome_id", "outcome id 重复", "scorecard", item_id)
        else:
            seen.add(item_id)
        for key in ("title", "metric", "unit"):
            if not _text(outcome.get(key)):
                _error(errors, "missing_outcome_field", f"outcome 缺少 {key}", "scorecard", item_id or str(index))
        direction = outcome.get("direction")
        if direction not in DIRECTIONS:
            _error(errors, "invalid_direction", f"direction 必须是 {DIRECTIONS}", "scorecard", item_id or str(index))
        for key in ("baseline", "target", "current"):
            if not _number(outcome.get(key)):
                _error(errors, "invalid_metric_value", f"{key} 必须是有限数字", "scorecard", item_id or str(index))
        evidence = outcome.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            _error(errors, "missing_outcome_evidence", "outcome 必须有至少一条一手证据", "scorecard", item_id or str(index))
        else:
            for i, ev in enumerate(evidence):
                if not isinstance(ev, dict) or not _text(ev.get("ref")) or not _text(ev.get("sampled_at")):
                    _error(errors, "invalid_outcome_evidence", f"evidence[{i}] 需含 ref 和 sampled_at", "scorecard", item_id or str(index))
        for key in ("verified_by", "verified_at"):
            if not _text(outcome.get(key)):
                _error(errors, "missing_outcome_verification", f"outcome 缺少 {key}", "scorecard", item_id or str(index))

        measured = "unknown"
        if direction in DIRECTIONS and all(_number(outcome.get(k)) for k in ("baseline", "target", "current")):
            current, target = outcome["current"], outcome["target"]
            if direction == "increase":
                measured = "met" if current >= target else "not_met"
            elif direction == "decrease":
                measured = "met" if current <= target else "not_met"
            elif direction == "zero":
                measured = "met" if current == target else "not_met"
        outcomes.append(
            {
                "id": item_id,
                "metric": outcome.get("metric"),
                "direction": direction,
                "baseline": outcome.get("baseline"),
                "target": outcome.get("target"),
                "current": outcome.get("current"),
                "measured_state": measured,
            }
        )
    return errors, warnings, outcomes


def _load(path, label):
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file), None
    except FileNotFoundError:
        return None, f"{label} 文件不存在: {path}"
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"{label} 无法读取或不是合法 JSON: {exc}"


def main(argv=None):
    parser = argparse.ArgumentParser(description="大衍 3.0 只读业务收口门禁：任务板 + Outcome 记分卡")
    parser.add_argument("--board", help="ops/ceo/task-board.json")
    parser.add_argument("--scorecard", help="ops/ceo/outcome-scorecard.json")
    parser.add_argument("--project-root", help="用于核验 artifact 相对路径的项目根目录")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    if not args.board and not args.scorecard:
        parser.error("至少提供 --board 或 --scorecard")

    errors, warnings = [], []
    report = {"ok": False, "board": None, "scorecard": None, "errors": errors, "warnings": warnings}
    if args.board:
        board, load_error = _load(args.board, "task-board")
        if load_error:
            errors.append({"scope": "board", "code": "input_error", "message": load_error})
        else:
            board_errors, board_warnings, summary = validate_task_board(board, args.project_root)
            errors.extend(board_errors)
            warnings.extend(board_warnings)
            report["board"] = {"path": args.board, **summary}
    if args.scorecard:
        scorecard, load_error = _load(args.scorecard, "outcome-scorecard")
        if load_error:
            errors.append({"scope": "scorecard", "code": "input_error", "message": load_error})
        else:
            score_errors, score_warnings, outcomes = validate_outcome_scorecard(scorecard)
            errors.extend(score_errors)
            warnings.extend(score_warnings)
            report["scorecard"] = {"path": args.scorecard, "outcomes": outcomes, "outcome_count": len(outcomes)}

    report["ok"] = len(errors) == 0
    if errors and any(e.get("code") == "input_error" for e in errors):
        code = 2
    else:
        code = 0 if report["ok"] else 1

    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("GATE: " + ("PASS" if report["ok"] else "FAIL"))
        if report["board"]:
            print(
                "BOARD: tasks={tasks} done={done} review={review} in_progress={in_progress}".format(
                    done=report["board"].get("by_status", {}).get("done", 0),
                    review=report["board"].get("by_status", {}).get("review", 0),
                    in_progress=report["board"].get("by_status", {}).get("in_progress", 0),
                    **report["board"],
                )
            )
        if report["scorecard"]:
            for outcome in report["scorecard"]["outcomes"]:
                print(
                    "OUTCOME {id}: {state} | {metric} current={current} target={target} ({direction})".format(
                        state=outcome["measured_state"], **outcome
                    )
                )
        for err in errors:
            prefix = f"[{err.get('scope')}"
            if err.get("id"):
                prefix += f" {err['id']}"
            prefix += "]"
            print(f" - {prefix} {err.get('code')}: {err.get('message')}")
        for warning in warnings:
            print(f" ! {warning}")
    return code


if __name__ == "__main__":
    sys.exit(main())
