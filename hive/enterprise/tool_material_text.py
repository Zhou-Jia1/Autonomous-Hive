"""Read verified original bytes without making an ordinary task-file copy."""
import asyncio
import io
import os
import tempfile
import zipfile
from pathlib import Path

from hive.store import ConflictError

MAX_TEXT = 2_000_000


def _archive(raw):
    archive = zipfile.ZipFile(io.BytesIO(raw))
    entries = archive.infolist()
    if len(entries) > 20000 or sum(entry.file_size for entry in entries) > 128_000_000:
        archive.close()
        raise ConflictError("原件展开后过大，请拆分原件再读取。")
    if any(entry.flag_bits & 1 for entry in entries):
        archive.close()
        raise ConflictError("此原件已加密，请提供可读取的正式版本。")
    archive.close()


def _sections(raw, suffix):
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            raise ConflictError("此PDF已加密，请提供可读取的正式版本。")
        for number, page in enumerate(reader.pages, 1):
            yield f"第 {number} 页\n{page.extract_text() or ''}\n"
    elif suffix == ".docx":
        from docx import Document

        _archive(raw)
        document = Document(io.BytesIO(raw))
        for paragraph in document.paragraphs:
            yield paragraph.text + "\n"
        for number, table in enumerate(document.tables, 1):
            yield f"表格 {number}\n"
            for row in table.rows:
                yield " | ".join(cell.text for cell in row.cells) + "\n"
    elif suffix == ".xlsx":
        from openpyxl import load_workbook

        _archive(raw)
        workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            for sheet in workbook:
                yield f"工作表：{sheet.title}\n"
                for row in sheet.iter_rows(values_only=True):
                    yield " | ".join("" if value is None else str(value) for value in row) + "\n"
        finally:
            workbook.close()
    elif suffix in {".txt", ".md", ".csv", ".json", ".xml", ".html", ".htm", ".log", ".yaml", ".yml", ".tsv", ""}:
        if b"\x00" in raw[:8192] and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise ConflictError("此原件不能按纯文本读取，请提供受支持的文档格式。")
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            yield raw.decode("utf-16")
        else:
            try:
                yield raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                yield raw.decode("gb18030")
    else:
        raise ConflictError("此原件格式尚无正式文本读取器，请使用PDF、DOCX、XLSX、文本或图片原件。")


def material_text(store, material, raw):
    suffix = Path(material["name"]).suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".gif"}:
        from hive.enterprise.tool_materials import _directory_chain
        from hive.ocr import recognize

        directory = _directory_chain(Path(store.data_dir).absolute() / "enterprise_original_ocr", create=True)
        # OCR only receives a fresh host-controlled spool containing the exact
        # verified bytes, never the potentially replaced original path.
        with tempfile.TemporaryDirectory(prefix="original-", dir=directory) as temporary:
            path = Path(temporary) / ("original" + suffix)
            with path.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            result = asyncio.run(recognize(path))
            text = result["text"]
        return {"text": text[:MAX_TEXT], "extraction": "windows_ocr", "truncated": len(text) > MAX_TEXT,
                "evidence_note": "OCR转录仅用于阅读，数值、日期及结论仍应对照原件核验。"}
    pieces, size, truncated = [], 0, False
    for section in _sections(raw, suffix):
        remaining = MAX_TEXT - size
        if len(section) > remaining:
            pieces.append(section[:remaining])
            truncated = True
            break
        pieces.append(section)
        size += len(section)
    text = "".join(pieces)
    if suffix == ".pdf" and not any(char.isalnum() for line in text.splitlines() if not line.startswith("第 ") for char in line):
        return {"text": "", "extraction": "pdf_text", "requires_ocr": True,
                "reason": "此PDF未提取到正文，可能是扫描件；须经获准的PDF OCR服务核验。", "truncated": False}
    return {"text": text, "extraction": {".pdf": "pdf_text", ".docx": "docx", ".xlsx": "xlsx"}.get(suffix, "text"),
            "truncated": truncated}
