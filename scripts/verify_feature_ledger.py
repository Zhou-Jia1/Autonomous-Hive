"""Validate coverage of the agreed feature baseline without inventing completion."""

import argparse
import json
from collections import Counter
from pathlib import Path

STATES = {"unverified", "partial", "verified", "missing", "external_dependency"}
ENDPOINTS = {"pc_web", "mobile_web", "console", "api", "worker", "storage"}


def validate_ledger(ledger, baseline, root):
    root = Path(root).resolve()
    if ledger.get("schema_version") != "1.0":
        raise ValueError("验收账本版本必须为1.0。")
    expected = {feature["id"]: feature for feature in baseline["features"]}
    records = ledger.get("features")
    if not isinstance(records, list):
        raise TypeError("账本features必须为数组。")
    found = set()
    for record in records:
        code = record.get("id")
        if code not in expected or code in found:
            raise ValueError(f"无效或重复的功能编号：{code}")
        found.add(code)
        original = expected[code]
        if record.get("module_id") != original["module_id"] or record.get("name") != original["name"]:
            raise ValueError(f"功能名称或模块偏离基线：{code}")
        if record.get("status") not in STATES:
            raise ValueError(f"无效验收状态：{code}")
        for field in ["evidence", "remaining", "endpoints"]:
            if not isinstance(record.get(field), list) or not all(
                isinstance(value, str) for value in record[field]
            ):
                raise ValueError(f"{code}的{field}必须为字符串数组。")
        if set(record["endpoints"]) - ENDPOINTS:
            raise ValueError(f"{code}包含未定义端点。")
        if record["status"] == "verified" and (not record["evidence"] or record["remaining"]):
            raise ValueError(f"已验证功能必须有证据且无剩余条件：{code}")
        if record["status"] in {"partial", "missing", "external_dependency"} and not record["remaining"]:
            raise ValueError(f"未完成功能必须说明剩余工作或外部条件：{code}")
        for evidence in record["evidence"]:
            path = (root / evidence.split("::", 1)[0]).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError(f"{code}证据不存在或越过工作区：{evidence}")
    if found != set(expected):
        raise ValueError("账本缺少功能：" + ",".join(sorted(set(expected) - found)))
    counts = Counter(record["status"] for record in records)
    by_layer = {}
    for record in records:
        layer = expected[record["id"]]["layer"]
        by_layer.setdefault(layer, Counter())[record["status"]] += 1
    return {
        "total": len(records),
        "status_counts": {state: counts[state] for state in sorted(STATES)},
        "by_layer": {layer: dict(value) for layer, value in by_layer.items()},
        "all_features_verified": counts["verified"] == len(expected),
        "scope": "功能条目证据状态，不等同测试用例数量或企业成熟度评分",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    args = parser.parse_args()
    root = Path(args.root).resolve()
    baseline = json.loads((root / "docs/ai-cop/功能目录.json").read_text(encoding="utf-8"))
    ledger = json.loads((root / "docs/enterprise/功能验收账本.json").read_text(encoding="utf-8"))
    result = validate_ledger(ledger, baseline, root)
    (root / "docs/enterprise/功能验收统计.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
