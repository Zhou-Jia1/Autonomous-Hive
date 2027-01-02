"""Human-readable delivery and reproducible evidence indices from a frozen report."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile

from .evidence import redact


def literal(value):
    """Project free text as a single literal Markdown field, including table cells."""
    value = " ".join(str(redact(str(value))).split())
    return re.sub(r"([\\`*_{}\[\]()<>#+.!|~&:-])", r"\\\1", value)


def evidence_index(snapshot):
    references = {}
    for collection, field in (("findings", "finding_ids"), ("checks", "receipt_ids"),
                              ("offline_verifications", "verification_ids")):
        for record in snapshot.get(collection, []):
            for identifier in set(record.get("evidence_ids", [])):
                references.setdefault(identifier, {}).setdefault(field, set()).add(record["id"])

    def links(identifier):
        record = references.pop(identifier, {})
        return {field: sorted(record.get(field, set())) for field in ("finding_ids", "receipt_ids", "verification_ids")}

    index = []
    for item in sorted(snapshot.get("evidence", []), key=lambda row: row["id"]):
        row = {key: item[key] for key in ("id", "sha256", "evidence_type", "size_bytes") if key in item}
        row.update(links(item["id"]))
        index.append(row)
    return {"evidence": index, "references_without_metadata": [
        {"id": key, **links(key)} for key in sorted(references)
    ]}


def markdown(snapshot, identifier, digest):
    summary = snapshot.get("coverage", {}).get("summary", {})
    lines = [
        "# " + literal(snapshot["title"]), "",
        "项目　" + literal(snapshot["project"]["name"]), "",
        "报告编号　" + literal(identifier), "",
        "原始 JSON 的 SHA-256　" + digest, "",
        "运行　" + literal(snapshot.get("run_id") or "项目范围快照"), "",
        "## 项目范围", "",
    ]
    for target in snapshot["project"].get("targets", []):
        lines.append("- " + literal(target["url"]) + "　路径 " + literal(target.get("path_prefix") or "/")
                     + ("　含子域名" if target.get("include_subdomains") else ""))
    lines.extend(["", "## 检查覆盖", ""])
    for label, key in (("计划检查", "total"), ("已取得有效回执", "tested"), ("通过", "passed"),
                       ("观察", "observed"), ("未测", "unreviewed"), ("失败", "failed"),
                       ("跳过", "skipped"), ("受阻", "blocked")):
        lines.append(f"- {label}　{literal(summary.get(key, '未记录'))}")
    edges = snapshot.get("coverage", {}).get("edges", [])
    if edges:
        lines.extend(["", "| 资产编号 | 检查 | 结果 | 回执编号 |", "|---|---|---|---|"])
        for edge in edges:
            lines.append("| " + " | ".join(literal(edge.get(key) or "未记录") for key in
                                          ("asset_id", "check_id", "status", "receipt_id")) + " |")
    lines.extend(["", "## 观察与问题", ""])
    for finding in snapshot.get("findings", []):
        lines.extend(["### " + literal(finding["title"]), "",
                      "分类 / 严重度 / 处置　" + " / ".join(literal(finding.get(key, "未记录"))
                                                  for key in ("classification", "severity", "status")), ""])
        if finding.get("description"):
            lines.extend([literal(finding["description"]), ""])
        if finding.get("state_reason"):
            lines.extend(["处置原因　" + literal(finding["state_reason"]), ""])
        refs = "、".join(literal(key) for key in finding.get("evidence_ids", []))
        lines.extend(["证据引用　" + (refs or "未关联"), ""])
    if not snapshot.get("findings"):
        lines.extend(["快照未记录问题。", ""])
    lines.extend(["## 证据索引", "", "| 证据编号 | 类型 | 字节 | SHA-256 |", "|---|---|---:|---|"])
    for proof in snapshot.get("evidence", []):
        lines.append("| " + " | ".join(literal(proof.get(key, "未记录"))
                                       for key in ("id", "evidence_type", "size_bytes", "sha256")) + " |")
    if snapshot.get("offline_verifications"):
        lines.extend(["", "## 离线核验回执", ""])
        for record in snapshot["offline_verifications"]:
            lines.append("- " + " · ".join(literal(record.get(key) or "未记录") for key in
                                          ("id", "check_id", "status")))
    lines.extend(["", "## 核验范围与限制", ""])
    lines.extend("- " + literal(note) for note in snapshot.get("limitations", []))
    return "\n".join(lines) + "\n"


def export_review(service, actor, identifier, *, bundle=False):
    raw = service.report_content(actor, identifier)
    digest = hashlib.sha256(raw).hexdigest()
    snapshot = json.loads(raw)
    document = markdown(snapshot, identifier, digest).encode("utf-8")
    if not bundle:
        return document

    def json_bytes(value):
        return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")

    files = {"report.md": document, "evidence-index.json": json_bytes(evidence_index(snapshot))}
    files["manifest.json"] = json_bytes({
        "schema_version": 1, "report_id": identifier, "source_snapshot_sha256": digest,
        "includes_raw_evidence": False,
        "files": {name: hashlib.sha256(content).hexdigest() for name, content in files.items()},
    })
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(zipfile.ZipInfo(name), content, compress_type=zipfile.ZIP_DEFLATED)
    return buffer.getvalue()
