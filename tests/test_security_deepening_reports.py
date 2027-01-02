import io
import json
import zipfile

from test_security_domain import domain as _domain
from test_security_domain import project

from hive.security_workbench.report_export import export_docx
from hive.security_workbench.verification import VerificationService

domain = _domain


def test_report_and_word_freeze_offline_receipts_without_raw_token(domain):
    service, actor, *_ = domain
    p = project(domain)
    receipt = VerificationService(service).verify(
        actor,
        p["id"],
        {"check_id": "jwt.configuration", "sample": {"token": "private-token-test-marker"}},
        "verify",
    )
    report = service.create_report(actor, p["id"], {}, "report")
    raw = service.report_content(actor, report["id"])
    content = json.loads(raw)
    assert [row["id"] for row in content["offline_verifications"]] == [receipt["id"]]
    assert "private-token-test-marker" not in raw.decode()
    blob = export_docx(service, actor, report["id"])
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        xml = archive.read("word/document.xml").decode()
        assert "jwt.configuration" in xml and "unknown" in xml
        assert "private-token-test-marker" not in xml
    VerificationService(service).verify(
        actor, p["id"], {"check_id": "jwt.configuration", "sample": {}}, "later"
    )
    assert service.report_content(actor, report["id"]) == raw
