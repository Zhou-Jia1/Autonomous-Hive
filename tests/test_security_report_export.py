import io
import zipfile
from xml.etree import ElementTree as ET

import pytest
from test_security_domain import domain as _domain
from test_security_domain import project

from hive.store import NotFoundError

domain = _domain


def test_docx_is_repeatable_valid_xml_from_immutable_report(domain):
    from hive.security_workbench.report_export import export_docx

    service, actor, *_ = domain
    p = project(domain)
    proof = service.record_evidence(actor, p["id"], {"content": "keep secret originals out"}, "evidence")
    f = service.create_finding(
        actor, p["id"], {"title": "<风险 & 核验>", "evidence_ids": [proof["id"]]}, "finding"
    )
    report = service.create_report(actor, p["id"], {"title": "授权范围核验"}, "report")
    blob = export_docx(service, actor, report["id"])
    service.update_finding(actor, f["id"], {"version": f["version"], "title": "changed after report"}, "edit")
    assert blob == export_docx(service, actor, report["id"])
    with zipfile.ZipFile(io.BytesIO(blob)) as doc:
        for name in doc.namelist():
            ET.fromstring(doc.read(name))
        content = doc.read("word/document.xml").decode()
        assert "&lt;风险 &amp; 核验&gt;" in content
        assert "changed after report" not in content
        assert "keep secret originals out" not in content
        assert 'TargetMode="External"' not in content
        assert report["sha256"] in content
    single = export_docx(service, actor, report["id"], finding_id=f["id"])
    assert single != blob
    with pytest.raises(NotFoundError):
        export_docx(service, actor, report["id"], finding_id="unknown")
