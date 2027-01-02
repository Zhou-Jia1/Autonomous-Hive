"""Actual PDF/Word/Excel/text originals, inert formulas and local OCR spool."""
import io
import os
import zipfile
from types import SimpleNamespace

import pytest

from hive.enterprise.tool_material_text import material_text
from hive.store import ConflictError


def test_verified_bytes_pdf_docx_and_xlsx_read_actual_text_and_tables(tmp_path):
    from docx import Document
    from openpyxl import Workbook
    from reportlab.pdfgen.canvas import Canvas

    store = SimpleNamespace(data_dir=tmp_path)
    pdf = io.BytesIO()
    canvas = Canvas(pdf)
    canvas.drawString(20, 700, "Verified original 12345")
    canvas.save()
    assert "Verified original 12345" in material_text(store, {"name": "original.pdf"}, pdf.getvalue())["text"]
    document = Document()
    document.add_paragraph("真实中文原件正文")
    document.add_table(rows=1, cols=2).rows[0].cells[1].text = "表格数值123.45"
    stream = io.BytesIO()
    document.save(stream)
    text = material_text(store, {"name": "original.docx"}, stream.getvalue())["text"]
    assert "真实中文原件正文" in text and "表格数值123.45" in text
    workbook = Workbook()
    workbook.active.append(["采购金额", "未执行的公式"])
    workbook.active.append(["123.4500", '=HYPERLINK("https://unvisited.invalid","inert")'])
    excel = io.BytesIO()
    workbook.save(excel)
    text = material_text(store, {"name": "original.xlsx"}, excel.getvalue())["text"]
    assert "123.4500" in text and "=HYPERLINK" in text
    assert not list(tmp_path.iterdir())


def test_text_encodings_scanned_pdf_and_unsupported_original_are_explicit(tmp_path):
    from pypdf import PdfWriter

    store = SimpleNamespace(data_dir=tmp_path)
    for raw in ("中文原件".encode("utf-8-sig"), "中文原件".encode("utf-16"), "中文原件".encode("gb18030")):
        assert material_text(store, {"name": "original.txt"}, raw)["text"] == "中文原件"
    pdf = PdfWriter()
    pdf.add_blank_page(width=100, height=100)
    raw = io.BytesIO()
    pdf.write(raw)
    result = material_text(store, {"name": "scan.pdf"}, raw.getvalue())
    assert result["requires_ocr"] is True and not result["text"]
    with pytest.raises(ConflictError):
        material_text(store, {"name": "unparsed.exe"}, b"MZ")
    compressed = io.BytesIO()
    with zipfile.ZipFile(compressed, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("huge.xml", b"a" * 128_000_001)
    with pytest.raises(ConflictError, match="展开"):
        material_text(store, {"name": "large.docx"}, compressed.getvalue())


def test_actual_image_ocr_uses_verified_host_spool_and_removes_it(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    store = SimpleNamespace(data_dir=tmp_path)
    image = Image.new("RGB", (850, 120), "white")
    font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 44) if os.name == "nt" else ImageFont.load_default()
    ImageDraw.Draw(image).text((20, 25), "Verified original 12345", font=font, fill="black")
    stream = io.BytesIO()
    image.save(stream, "PNG")
    if os.name != "nt":
        with pytest.raises(ValueError, match="Windows OCR"):
            material_text(store, {"name": "original.png"}, stream.getvalue())
    else:
        result = material_text(store, {"name": "original.png"}, stream.getvalue())
        assert "12345" in result["text"] and result["extraction"] == "windows_ocr"
    assert not list((tmp_path / "enterprise_original_ocr").iterdir())
