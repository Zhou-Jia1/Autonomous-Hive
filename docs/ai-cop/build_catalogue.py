"""Build a product requirements catalogue; does not alter HIVE runtime or data."""

from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LAYERS = {
    "L1": "工作入口与协作",
    "L2": "组织与业务构建",
    "L3": "经营与客户业务",
    "L4": "资源与履约业务",
    "L5": "知识、数据与集成",
    "L6": "AI执行与进化",
    "L7": "平台运行保障",
    "L8": "治理、行业与生态",
}
SOURCES = {
    "S01": ("致远 AI-COP / A8 产品范围", "https://www.seeyon.com/NewPro/desc/id/66.html"),
    "S02": ("致远 BPM 流程平台", "https://www.seeyon.com/NewPro/desc/id/20.html"),
    "S03": ("致远低代码定制平台", "https://www.seeyon.com/NewPro/desc/id/19.html"),
    "S04": ("致远组织管理", "https://www.seeyon.com/NewPro/desc/id/23.html"),
    "S05": ("泛微数字化运营与集成范围", "https://www.weaver.com.cn/new/solutions/digital/operation.html"),
    "S06": ("泛微表单、流程与集成", "https://www.weaver.com.cn/new/product/bpm/function.html"),
    "S07": ("泛微身份与组织集成", "https://esb.weaver.com.cn/user/"),
    "S08": ("蓝凌数智协同范围", "https://www.landray.com.cn/static-old/solution/ekp/index.html"),
    "S09": ("致远智能知识库", "https://www.seeyon.com/NewPro/desc/id/56.html"),
    "S10": ("致远 CoMi 智能体扩展范围", "https://www.seeyon.com/NewPro/desc/id/59.html"),
}


def load_modules():
    modules = []
    current = None
    for source in sorted((ROOT / "source").glob("*.txt")):
        for line_number, raw in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
            raw = raw.strip()
            if not raw:
                continue
            if raw.startswith("@@ "):
                parts = raw[3:].split("|")
                if len(parts) != 8:
                    raise ValueError(f"Invalid module {source.name}:{line_number}")
                code, layer, name, actors, objects, delivery, dependencies, sources = parts
                current = {
                    "id": code, "layer_id": layer, "layer": LAYERS[layer], "name": name,
                    "actors": actors, "objects": objects, "delivery": delivery,
                    "dependencies": dependencies.split(",") if dependencies else [],
                    "sources": sources.split(","), "features": [],
                }
                modules.append(current)
            else:
                if current is None or "|" not in raw:
                    raise ValueError(f"Invalid feature {source.name}:{line_number}")
                name, acceptance = raw.split("|", 1)
                current["features"].append({
                    "id": f'{current["id"]}-{len(current["features"]) + 1:02}',
                    "name": name, "acceptance": acceptance,
                    "implementation_status": "未逐项核验", "vendor_support": "未逐项核验",
                })
    ids = {m["id"] for m in modules}
    if len(ids) != len(modules):
        raise ValueError("Duplicate module id")
    feature_ids = set()
    for module in modules:
        if not module["features"]:
            raise ValueError(f'Empty module {module["id"]}')
        names = [f["name"] for f in module["features"]]
        if len(set(names)) != len(names):
            raise ValueError(f'Duplicate feature name in {module["id"]}')
        if set(module["dependencies"]) - ids:
            raise ValueError(f'Unknown dependency in {module["id"]}')
        if set(module["sources"]) - set(SOURCES):
            raise ValueError(f'Unknown reference in {module["id"]}')
        for feature in module["features"]:
            if feature["id"] in feature_ids or not feature["name"] or not feature["acceptance"]:
                raise ValueError("Invalid feature")
            feature_ids.add(feature["id"])
    by_id = {m["id"]: m for m in modules}
    visited, active = set(), set()

    def visit(code):
        if code in active:
            raise ValueError(f"Dependency cycle: {code}")
        if code in visited:
            return
        active.add(code)
        for dependency in by_id[code]["dependencies"]:
            visit(dependency)
        active.remove(code)
        visited.add(code)

    for code in by_id:
        visit(code)
    return sorted(modules, key=lambda m: (m["layer_id"], m["id"]))


def flattened(modules):
    return [
        {
            "id": f["id"], "layer": m["layer"], "module_id": m["id"], "module": m["name"],
            "name": f["name"], "actors": m["actors"], "objects": m["objects"],
            "acceptance": f["acceptance"], "delivery": m["delivery"],
            "dependencies": ", ".join(m["dependencies"]),
            "implementation_status": f["implementation_status"],
            "vendor_support": f["vendor_support"], "reference_ids": ", ".join(m["sources"]),
        }
        for m in modules for f in m["features"]
    ]


def write_markdown(modules, rows, stats):
    result = [
        "# AI-COP 类企业协同运营系统：功能拆解总册", "",
        "日期：2026-11-10。版本：功能研究基线 v1。", "",
        f'本册拆为 **{len(LAYERS)} 层、{len(modules)} 个模块、{len(rows)} 个功能点**。', "",
        "本轮梳理产品功能，不部署新模块，不改变正在运行的任务和授权。条目是自研需求建议；现有系统及各厂商产品是否支持，均未逐项核验，不能据此宣称已上线或全面对标。", "",
        "入口：[离线可搜索目录](ai-cop/功能地图.html) · [Excel 可打开清单](ai-cop/功能点清单.csv) · [结构化目录](ai-cop/功能目录.json) · [对象、状态与业务链路](ai-cop/功能边界与业务链路.md)。", "",
        "## 拆解口径", "",
        "层 → 模块 → 功能点 → 功能契约 → 端到端场景。功能点至少包含动作与可观察结果；模块给出参与者、业务对象、承接方式和主要依赖。接口字段与完整用例属于下一步详细需求，不把本册误作实施计划。", "",
        "- 平台内建：共用的组织、数据、流程、AI与运行能力。", 
        "- 业务应用：使用共用底座建设的业务模块，不表示当前已经可配置运行。",
        "- 集成优先：由专业系统提供关键事实或执行结果，平台提供协同与核对。",
        "- 行业可选：按行业和企业制度配置的扩展，不默认开启。", "",
        "这些分类表示主要承接方式。单一模块仍可同时包含平台页面和外部连接；边界以功能描述与业务链路为准。依赖是主要前置能力，不是硬编码执行DAG，也不表示完整部署依赖图。", "",
        "## 共同规则", "",
        "1. 业务记录、流程实例、AI任务、工蜂身份和外部操作分别编号，通过引用关联，不混作同一状态。",
        "2. 页面、接口、搜索、导出、通知、AI上下文和后台任务执行一致的数据访问规则。",
        "3. 同一通用能力只定义一处；采购审批、合同审批等复用流程能力，业务模块只定义本领域差异。",
        "4. 原件、草稿、最终成果和验证意见分开保存；生成文本不代表外部业务已经完成。",
        "5. 等待人员、缺少资料、权限失效、临时故障和未知写入结果分别处理。",
        "6. AI可动态生成工蜂与子目标，岗位入口和应用目录不限定工蜂种类。",
        "7. 保留编排、混合、蜂巢模式；切换不越过业务约束和有效授权。",
        "8. 不增加默认Token总量硬上限；资源调度仍需动态背压，用户已配置授权条件继续生效。",
        "9. 个人与团队记忆分层，跨租户经验共享须明确授权与脱敏。",
        "10. 功能完成要有实际对象、权限、操作、结果、失败处理和必要验证，不能只验收菜单或演示。", "",
        "## 层级地图", "", "| 层 | 模块数 | 功能点数 | 说明 |", "| --- | ---: | ---: | --- |",
    ]
    notes = {
        "L1": "用户如何进入、协作与查看成果", "L2": "组织权限、对象、表单、流程和应用构建",
        "L3": "从经营目标、客户到交付和服务", "L4": "预算、人力、物资、履约和服务保障",
        "L5": "知识和数据成为可查、可用、可追溯的资产", "L6": "智能体如何执行、恢复、验证和学习",
        "L7": "部署、运行、保护、迁移和扩展", "L8": "企业治理和行业差异的应用包",
    }
    for layer_id, layer in LAYERS.items():
        ms = [m for m in modules if m["layer_id"] == layer_id]
        result.append(f'| {layer_id} {layer} | {len(ms)} | {sum(len(m["features"]) for m in ms)} | {notes[layer_id]} |')
    result.extend(["", "## 模块索引", "", "| 编号 | 模块 | 功能数 | 主要承接 |", "| --- | --- | ---: | --- |"])
    for m in modules:
        result.append(f'| [{m["id"]}](#{m["id"].lower()}) | {m["name"]} | {len(m["features"])} | {m["delivery"]} |')
    for layer_id, layer in LAYERS.items():
        result.extend(["", f"## {layer_id} {layer}", ""])
        for m in [m for m in modules if m["layer_id"] == layer_id]:
            result.extend([
                f'<a id="{m["id"].lower()}"></a>', f'### {m["id"]} {m["name"]}', "",
                f'参与者：{m["actors"]}。业务对象：{m["objects"]}。', "",
                f'承接：{m["delivery"]}。主要依赖：{", ".join(m["dependencies"]) or "组织根能力，无目录内前置依赖"}。', "",
                "| 功能编号 | 功能 | 行为边界与验收要点 |", "| --- | --- | --- |",
            ])
            for f in m["features"]:
                result.append(f'| {f["id"]} | {f["name"]} | {f["acceptance"]} |')
    result.extend(["", "## 官方参考与证据边界", "",
        "以下资料只用于理解同类产品的模块边界。各条目的细化、失败路径、依赖和验收描述由本项目独立提出；引用不是厂商逐项支持证明，也不是采购许可清单。产品具体版本、选配、生态包和定制范围需另行核对。", ""])
    for code, (title, url) in SOURCES.items():
        result.append(f"- {code} [{title}]({url})")
    result.extend(["", "## 后续核验登记规则", "",
        "本册所有实现状态及厂商支持状态均初始化为“未逐项核验”。后续须记录实际版本、代码/界面入口、使用条件、正常与失败路径证据，才能标记已具备、部分具备或缺失。不能因文件存在、接口返回200或营销页提及模块就直接标记完整实现。", "",
        "下一步由这份功能目录选择业务链路，补充字段、状态转换、接口契约、权限矩阵和场景用例；届时再形成分模块实施计划。", "",
    ])
    (ROOT.parent / "AI-COP-功能拆解总册.md").write_text("\n".join(result), encoding="utf-8")


def write_csv(rows):
    columns = [
        ("id", "功能编号"), ("layer", "层级"), ("module_id", "模块编号"), ("module", "模块"),
        ("name", "功能"), ("actors", "参与者"), ("objects", "业务对象"),
        ("acceptance", "行为边界与验收要点"), ("delivery", "主要承接"),
        ("dependencies", "主要依赖"), ("implementation_status", "现有实现核验"),
        ("vendor_support", "厂商支持核验"), ("reference_ids", "模块参考资料编号"),
    ]
    with (ROOT / "功能点清单.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow([label for _, label in columns])
        writer.writerows([[row[key] for key, _ in columns] for row in rows])


def build():
    modules = load_modules()
    rows = flattened(modules)
    stats = {
        "date": "2026-11-10", "layers": len(LAYERS), "modules": len(modules), "features": len(rows),
        "by_layer": dict(Counter(row["layer"] for row in rows)),
        "by_delivery": dict(Counter(row["delivery"] for row in rows)),
        "status": "产品功能研究基线，未逐项核验实现或厂商支持",
    }
    payload = {
        "schema_version": "1.0", "stats": stats, "layers": LAYERS, "modules": modules,
        "features": rows, "sources": {code: {"title": title, "url": url} for code, (title, url) in SOURCES.items()},
    }
    (ROOT / "功能目录.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    write_csv(rows)
    write_markdown(modules, rows, stats)
    template = (ROOT / "catalogue_template.html").read_text(encoding="utf-8")
    embedded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    rendered = template.replace("__CATALOGUE_JSON__", embedded)
    if "__CATALOGUE_JSON__" in rendered:
        raise ValueError("Unreplaced template placeholder")
    (ROOT / "功能地图.html").write_text(rendered, encoding="utf-8")
    (ROOT / "目录统计.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    build()
