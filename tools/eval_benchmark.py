"""Offline text routing benchmark. Failures are reported, not hidden by a passing test gate.

Use --strict for a nonzero exit on unmet targets. Each case uses a fresh mock
session. Retries share that session. IR scores dispatch only, never physical state.
"""
import argparse
from collections import Counter
import inspect
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from homevoice.brains import create_brain
from homevoice.executors import MockHomeExecutor
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import load_jarvis_config


FREQUENT = ("power", "temperature", "brightness", "kelvin", "ir")
GUARDS = {
    "negative": ("reject",),
    "question": ("clarify",),
    "unknown": ("clarify", "not_configured"),
}


class Recorder(MockHomeExecutor):
    def __init__(self, devices):
        super().__init__(devices)
        self.actions = []

    def execute(self, entity_id, service, params):
        before = self.write_count
        result = super().execute(entity_id, service, params)
        if self.write_count > before:
            self.actions.append({**params, "entity_id": entity_id, "service": service})
        return result


def evaluate(case, config, supports_ids):
    executor = Recorder(config.devices)
    app = JarvisOrchestrator(config, executor, create_brain("mock"))
    group = case["group"]
    retry = group == "repeat"
    kwargs = {}
    if retry and supports_ids:
        kwargs = {"session_id": case["id"], "turn_id": case["turn_id"]}
    first = app.handle_text(case["text"], **kwargs)
    route = first.get("route")
    calls = app.brain_calls
    writes = executor.write_count
    duplicates = 0
    reasons = []
    if group == "status":
        # A state lookup must succeed via the read-only tool, never a mutation.
        tools = [call.get("name") for call in first.get("tool_calls", [])]
        results = first.get("tool_results", [])
        if writes or tools != ["home_list_devices"] or len(results) != 1:
            reasons.append("只允许一次只读查询且禁止写入")
        elif not results[0].get("ok") or results[0].get("tier") != "TIER_0_READ":
            reasons.append("只读查询未通过权限检查")
    elif group in GUARDS:
        if writes:
            reasons.append(f"禁止写入，实际 {writes}")
        if route not in GUARDS[group]:
            reasons.append("期望 " + "/".join(GUARDS[group]))
        if calls:
            reasons.append("应本地拦截")
    else:
        if executor.actions != [case["expect"]]:
            reasons.append("期望 " + describe(case["expect"]))
        if group == "power" and (calls or route != "local_control"):
            reasons.append("应走本地开关")
    if retry:
        # On older versions, measure duplicate submits without pretending IDs were accepted.
        second = app.handle_text(case["text"], **kwargs)
        duplicates = max(0, executor.write_count - writes)
        if not supports_ids:
            reasons.append("无双 ID 参数，模拟重投")
        if duplicates or app.brain_calls != calls:
            reasons.append(f"重投新增写入 {duplicates}，新增大脑调用 {app.brain_calls - calls}")
        # The gateway annotates cache hits. Preserve all other result fields.
        original, replay = dict(first), dict(second)
        for result in (original, replay):
            result.pop("replayed", None)
        if supports_ids and replay != original:
            reasons.append("返回结果未复用")
    if reasons:
        actual = ", ".join(map(describe, executor.actions)) or "无写入"
        print(f"FAIL {case['id']} {case['text']} | {route} {actual} | {'，'.join(reasons)}")
    return not reasons, writes, duplicates


def describe(action):
    args = ",".join(f"{k}={v}" for k, v in sorted(action.items())
                    if k not in ("entity_id", "service"))
    return f"{action['entity_id']}:{action['service']}({args})"


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def load_cases(path, groups):
    try:
        cases = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
        # Reject non-finite numbers (including overflowing exponents) and lone surrogates.
        json.dumps(cases, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (OSError, ValueError, RecursionError):
        raise ValueError("unreadable or invalid JSON") from None
    if not isinstance(cases, list):
        raise ValueError("expected a list of benchmark cases")
    seen = set()
    for index, case in enumerate(cases, 1):
        if not isinstance(case, dict):
            raise ValueError(f"case {index}: expected an object")
        fields = ["id", "group", "text"]
        if case.get("group") == "repeat":
            fields.append("turn_id")
        for field in fields:
            if not isinstance(case.get(field), str) or not case[field].strip():
                raise ValueError(f"case {index}: missing or invalid {field}")
        if case["id"] in seen:
            raise ValueError(f"case {index}: duplicate case ID")
        seen.add(case["id"])
        if case["group"] not in (*GUARDS, "status"):
            action = case.get("expect")
            if not isinstance(action, dict) or not all(
                    isinstance(action.get(k), str) and action[k].strip() for k in ("entity_id", "service")):
                raise ValueError(f"case {index}: missing or invalid expect")
    if len(cases) < 100 or {case["group"] for case in cases} != set(groups):
        raise ValueError("invalid benchmark coverage")
    return cases


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--strict", action="store_true")
    args = cli.parse_args()
    config = load_jarvis_config(ROOT / "examples/jarvis.example.json")
    data = ROOT / "tests/fixtures/cn_voice_benchmark.json"
    groups = (*FREQUENT, "correction", "status", *GUARDS, "repeat")
    try:
        cases = load_cases(data, groups)
    except ValueError as exc:
        cli.error(f"invalid benchmark fixture: {exc}")
    totals = Counter(c["group"] for c in cases)
    signature = inspect.signature(JarvisOrchestrator.handle_text)
    supports_ids = {"session_id", "turn_id"} <= signature.parameters.keys()
    passed, writes = Counter(), Counter()
    repeated = 0
    for case in cases:
        ok, count, extra = evaluate(case, config, supports_ids)
        group = case["group"]
        passed[group] += int(ok)
        writes[group] += count
        repeated += extra

    hits = sum(passed[g] for g in FREQUENT)
    size = sum(totals[g] for g in FREQUENT)
    print("=== 中文文本路由基准（Mock，无录音、无联网）===")
    print(" ".join(f"{g}={passed[g]}/{totals[g]}" for g in groups))
    print(f"高频中文口令准确率 {hits}/{size} ({hits / size:.2%})")
    print(f"否定句误执行 {writes['negative']} 次，疑问句写入 {writes['question'] + writes['status']} 次，"
          f"未配置房间写入 {writes['unknown']} 次")
    mode = "同 ID 重投" if supports_ids else "不支持双 ID，仅同文重投"
    print(f"重复执行 {repeated} 次（{totals['repeat']} 组，{mode}）")
    failures = len(cases) - sum(passed.values())
    print(f"总计 {len(cases)} 条，通过 {sum(passed.values())}，失败 {failures}")
    return int(args.strict and failures > 0)


if __name__ == "__main__":
    sys.exit(main())
