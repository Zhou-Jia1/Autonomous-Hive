"""Portable Word delivery derived exclusively from a frozen report snapshot."""

from __future__ import annotations

import io
import json
import re
import zipfile
from html import escape

from hive.store import NotFoundError

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _text(value):
    return escape(re.sub(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", str(value)))


def _paragraph(value, style=None):
    props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f'<w:p>{props}<w:r><w:t xml:space="preserve">{_text(value)}</w:t></w:r></w:p>'


def _table(headers, data):
    rows = [headers, *data]
    return (
        '<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/></w:tblPr>'
        + "".join(
            "<w:tr>" + "".join("<w:tc>" + _paragraph(cell) + "</w:tc>" for cell in row) + "</w:tr>"
            for row in rows
        )
        + "</w:tbl>"
    )


def export_docx(service, actor, identifier, *, finding_id=None):
    # report_content checks current owner/org access and archive integrity each download.
    with service.repo.read() as c:
        report = service._resource(c, actor, "security_reports", identifier)
        snapshot = json.loads(service.archive.read(actor, report["sha256"]))
    findings = snapshot.get("findings", [])
    if finding_id:
        findings = [item for item in findings if item["id"] == finding_id]
        if not findings:
            raise NotFoundError("此问题不在该不可变报告内。")
    out = [_paragraph(snapshot["title"] + (" · 单问题报告" if finding_id else ""), "Title")]
    project = snapshot["project"]
    out += [
        _paragraph("项目：" + project["name"]),
        _paragraph("报告标识：" + identifier),
        _paragraph("原始 JSON 快照 SHA-256：" + report["sha256"]),
        _paragraph("创建时间：" + str(report["created_at"])),
        _paragraph("运行：" + str(snapshot.get("run_id") or "项目范围快照")),
        _paragraph("一、授权目标与限制", "Heading1"),
        _paragraph(project.get("description", "")),
    ]
    for target in project.get("targets", []):
        out.append(_paragraph(f"{target['url']} · 路径前缀 {target.get('path_prefix', '/')}"))
    for limitation in snapshot.get("limitations", []):
        out.append(_paragraph(limitation))
    out.append(_paragraph("二、覆盖与检查回执", "Heading1"))
    out.append(_paragraph(json.dumps(snapshot.get("coverage", {}).get("summary", {}), ensure_ascii=False)))
    out.append(
        _table(
            ["检查", "资产", "状态", "证据数"],
            [
                [
                    row.get("check_id", ""),
                    row.get("asset_id", ""),
                    row.get("status", ""),
                    len(row.get("evidence_ids", [])),
                ]
                for row in snapshot.get("checks", [])
            ],
        )
    )
    out.append(_paragraph("三、观察与问题", "Heading1"))
    if not findings:
        out.append(_paragraph("报告快照中没有问题记录；这不代表未覆盖部分安全。"))
    for row in findings:
        out += [
            _paragraph(row.get("title", "观察"), "Heading2"),
            _paragraph(
                f"标识：{row['id']} · 分类：{row.get('classification', 'observation')} · "
                f"严重度：{row.get('severity', 'info')} · 处置：{row.get('status', 'open')}"
            ),
            _paragraph(row.get("description", "")),
            _paragraph("证据引用：" + ", ".join(row.get("evidence_ids", []))),
        ]
    out.append(_paragraph("四、证据链目录", "Heading1"))
    evidence = snapshot.get("evidence", [])
    if finding_id:
        selected = set(findings[0].get("evidence_ids", []))
        evidence = [row for row in evidence if row["id"] in selected]
    out.append(
        _table(
            ["证据标识", "SHA-256", "类型", "字节"],
            [
                [row["id"], row["sha256"], row.get("evidence_type", ""), row.get("size_bytes", 0)]
                for row in evidence
            ],
        )
    )
    out += [
        _paragraph("原始证据加密保留在有权账户的工作区；此导出不包含原始流量、令牌或凭据。"),
        _paragraph("五、离线样本核验", "Heading1"),
        _paragraph("仅说明所给样本的离线控制属性，不等同目标系统已验证存在漏洞。"),
        _table(
            ["核验", "历史回执状态", "证明范围", "证据引用"],
            [
                [
                    row.get("check_id", ""),
                    row.get("status", "unknown"),
                    row.get("proof_scope", "offline_supplied_sample_only"),
                    ", ".join(row.get("evidence_ids", [])),
                ]
                for row in snapshot.get("offline_verifications", [])
            ],
        ),
        _paragraph("六、目标验收", "Heading1"),
        _paragraph(
            json.dumps(
                snapshot.get(
                    "assurance",
                    {"status": "not_recorded", "reason": "此报告创建时未记录目标验收，不补写当前状态。"},
                ),
                ensure_ascii=False,
            )
        ),
    ]
    intelligence = snapshot.get("intelligence", {})
    if intelligence.get("matches") or intelligence.get("imports"):
        out += [
            _paragraph("七、情报关联与来源快照", "Heading1"),
            _paragraph("来源未联网核验，组件版本关联为待核对线索，不构成已确认漏洞。"),
            _table(
                ["资产", "组件", "公告", "关联状态"],
                [
                    [
                        row.get("asset_id", ""),
                        json.dumps(row.get("component", {}), ensure_ascii=False),
                        row.get("advisory_id", ""),
                        row.get("status", "unknown"),
                    ]
                    for receipt in intelligence.get("matches", [])
                    for row in receipt.get("results", [])
                ],
            ),
            _table(
                ["导入编号", "来源与日期", "快照哈希"],
                [
                    [
                        row["id"],
                        json.dumps(row.get("source", {}), ensure_ascii=False),
                        row.get("content_sha256", ""),
                    ]
                    for row in intelligence.get("imports", [])
                ],
            ),
        ]
    body = (
        "".join(out)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1200" w:bottom="1440" w:left="1200"/></w:sectPr>'
    )
    files = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>',
        "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/_rels/document.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
        "word/document.xml": f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>',
        "word/styles.xml": f'<w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:eastAsia="宋体"/><w:sz w:val="22"/></w:rPr></w:rPrDefault></w:docDefaults><w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:rPr><w:b/><w:sz w:val="36"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="Heading 1"/><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="Heading 2"/><w:rPr><w:b/><w:sz w:val="24"/></w:rPr></w:style><w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders><w:top w:val="single" w:sz="4"/><w:left w:val="single" w:sz="4"/><w:bottom w:val="single" w:sz="4"/><w:right w:val="single" w:sz="4"/><w:insideH w:val="single" w:sz="4"/><w:insideV w:val="single" w:sz="4"/></w:tblBorders></w:tblPr></w:style></w:styles>',
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            info = zipfile.ZipInfo(path, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + content)
    return buffer.getvalue()
