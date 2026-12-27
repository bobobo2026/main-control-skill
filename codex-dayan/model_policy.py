"""Codex dispatch policy. A catalog entry is an option, not proof of the active turn."""
import json
from pathlib import Path
from uuid import UUID

MODEL = "gpt-6.3-astra"
# Intersection with create_thread and send_message_to_thread. Neither accepts persistent.
EFFORT = ("medium", "high", "xhigh", "max", "ultra")
TIERS = ("常规", "专业", "专家")
FACTORS = ("complexity", "risk", "uncertainty", "expertise", "failureCost")
CREATE_PROMPT = "仅初始化本项目持久执行专线。只核角色，未登记是正常初始状态。最终只回复 READY。不做业务，不开页面，不发信，不递归派单，登记后另收任务。"
UNAVAILABLE = "当前目录、模态或专线不支持所需 GPT-6.3 Astra 档位（最低 medium），须换合规路径，已停止派单。"


def create_prompt(data):
    return CREATE_PROMPT + "\n" + data["taskId"] + " " + data["mainTurn"]


def compliant(model, thinking):
    return model == MODEL and thinking in EFFORT


def supported(modes):
    catalog = Path.home() / ".codex/models_cache.json"
    entries = json.loads(catalog.read_text())["models"]
    matches = [m for m in entries if m.get("slug") == MODEL and m.get("visibility") == "list"]
    if len(matches) != 1:
        return set()
    model = matches[0]
    inputs = model.get("input_modalities")
    if not isinstance(inputs, list) or not set(modes).issubset(inputs):
        return set()
    return {e["effort"] for e in model.get("supported_reasoning_levels", [])} & set(EFFORT)


def minimum(profile, previous=()):
    if profile.get("mixed") is not False:
        raise ValueError("混合任务先分拆，按独立交付分别评估")
    scores = [profile[key] for key in FACTORS]
    failures = profile["failures"]
    modes = profile["modalities"]
    if (any(type(v) is not int or v not in range(3) for v in scores)
            or type(failures) is not int or failures < 0
            or not isinstance(modes, list) or not modes or not set(modes) <= {"text", "image", "audio"}):
        raise ValueError("任务分级或模态无效")
    level = max(max(scores), int(bool(set(modes) - {"text"}))) + failures
    # Prior plans include stronger effort selected because a lower tier was unavailable.
    for thinking, attempts in previous:
        level = max(level, EFFORT.index(thinking) + max(0, failures - attempts))
    if "previousThinking" in profile:
        level = max(level, EFFORT.index(profile["previousThinking"]) + int(failures > 0))
    return min(level, len(EFFORT) - 1)


def candidates(profile, previous=()):
    level = minimum(profile, previous)
    modes = profile["modalities"]
    available = supported(modes)
    reasons = [f"{k}={profile[k]}" for k in FACTORS if profile[k]]
    reasons += ["输入=" + ",".join(modes), f"能力不足次数={profile['failures']}", "最低=" + EFFORT[level]]
    for i in range(level, len(EFFORT)):
        if EFFORT[i] in available:
            why = reasons + (["可用档位上调"] if i > level else [])
            yield dict(tier=TIERS[min(i, 2)], model=MODEL, thinking=EFFORT[i],
                       reason="，".join(why), status="requested")


def choose(options, line):
    if line.get("supportsSelection") is not True or line.get("supportsThinking", True) is not True:
        return None
    models = line.get("availableModels", [MODEL])
    levels = line.get("availableThinking", list(EFFORT))
    if not isinstance(models, list) or MODEL not in models or not isinstance(levels, list):
        return None
    return next((plan for plan in options if plan["thinking"] in levels), None)


def compare(request, model, effort):
    if not model or not effort:
        return dict(status="unverified")
    valid = (compliant(model, effort) and request.get("model") == model
             and request.get("thinking") == effort)
    return dict(status="matched" if valid else "mismatch", actualModel=model, actualThinking=effort)


def verify(data):
    # A matching pair of below-floor values cannot validate a dispatch.
    call, receipt, seen = data["call"], data["receipt"], data["observation"]
    args = call["arguments"]
    if not compliant(args.get("model"), args.get("thinking")):
        return dict(status="mismatch", reason="请求不符合 GPT-6.3 Astra medium 最低要求")
    if (seen.get("source") != "turn" or not seen.get("projectId") or receipt.get("error")
            or any(not isinstance(receipt.get(k), str) or receipt[k] != seen.get(k)
                   or str(UUID(receipt[k])) != receipt[k] for k in ("threadId", "turnId"))):
        return dict(status="unverified")
    if call["tool"] in ("create_thread","app_server_start"):
        right_target = args["target"]["projectId"] == seen["projectId"]
    elif is_probe(call):
        right_target = args["threadId"] == receipt["threadId"]
    elif call["tool"] == "send_message_to_thread":
        route = json.loads(args["prompt"].splitlines()[0].removeprefix("大衍路由 "))
        right_target = (route["source"] == args["threadId"] == receipt["threadId"]
                        and route["projectId"] == seen["projectId"])
        if route["model"] != args["model"] or route["thinking"] != args["thinking"]:
            return dict(status="mismatch")
    else:
        right_target = False
    if not right_target:
        return dict(status="unverified")
    return compare(args, seen.get("model"), seen.get("reasoningEffort"))


WAKE_PREFIX = "仅核验本项目持久专线能否唤醒。遵守角色检查，不做业务、不改文件、不用浏览器、不恢复历史工作、不发信。最终只回复 "


def wake_prompt(data, thread):
    import hashlib
    key = [data["projectId"], data["taskId"], data["mainTurn"], thread]
    return WAKE_PREFIX + "WAKE-" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:20]


def is_probe(call):
    return (call["tool"] == "send_message_to_thread"
            and call["arguments"]["prompt"].startswith(WAKE_PREFIX))
