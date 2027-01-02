"""Bounded file/data/document operations inside one task's workspace."""

import csv
import hashlib
import io
import json
import math
import re
import shutil
import sqlite3
import stat
import time
import uuid
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath, PureWindowsPath
from xml.sax.saxutils import escape


class LocalTools:
    def __init__(self, tools, task):
        self.tools, self.task = tools, task

    def path(self, name, write=False):
        parts = Path(name.replace("\\", "/")).parts
        if any(part in {".receipts", ".executions"} for part in parts):
            raise ValueError("Internal receipts and execution inputs are protected")
        if any(
            ":" in part
            or re.fullmatch(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part.rstrip(". "))
            for part in parts
        ):
            raise ValueError("Device names and alternate data streams are not workspace files")
        path = self.tools.scoped_path(self.task, name)
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def source(self, name, maximum=20_000_000):
        path = self.path(name)
        if not path.is_file() or path.stat().st_size > maximum:
            raise ValueError(f"Input must be a workspace file of at most {maximum} bytes")
        return path

    def target(self, name, overwrite=False):
        path = self.path(name, write=True)
        if path.exists() and not overwrite:
            raise ValueError("Target exists; choose a new path or explicitly enable overwrite")
        return path

    @staticmethod
    def save(path, raw):
        temporary = path.parent / f".pending-{uuid.uuid4().hex}"
        try:
            temporary.write_bytes(raw)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def result(self, path):
        return {
            "path": str(path.relative_to(self.tools.workspace(self.task))),
            "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    def execute(self, name, args):
        if name == "files.stat":
            path = self.source(args["path"], 100_000_000)
            return {**self.result(path), "modified_at": path.stat().st_mtime}
        if name == "files.search":
            return self.search(args)
        if name == "files.patch":
            path = self.source(args["path"], 5_000_000)
            text = path.read_text(encoding="utf-8")
            count = text.count(args["old"])
            if count != args.get("expected_count", 1):
                raise ValueError(f"Expected {args.get('expected_count', 1)} matches; observed {count}")
            raw = text.replace(args["old"], args["new"]).encode("utf-8")
            if len(raw) > 5_000_000:
                raise ValueError("Patched file exceeds 5 MB")
            self.save(path, raw)
            return {**self.result(path), "replacements": count}
        if name in {"files.copy", "files.move"}:
            source = self.source(args["source"], 100_000_000)
            target = self.target(args["destination"], args.get("overwrite", False))
            if source == target:
                raise ValueError("Source and destination must differ")
            if name == "files.move":
                source.replace(target)
            else:
                self.save(target, source.read_bytes())
            return self.result(target)
        if name in {"table.read", "table.query"}:
            columns, rows = self.table(args)
            if name == "table.query":
                with closing(sqlite3.connect(":memory:")) as connection:
                    fields = ", ".join('"' + column.replace('"', '""') + '"' for column in columns)
                    connection.execute(f"CREATE TABLE data ({fields})")
                    connection.executemany(
                        f"INSERT INTO data VALUES ({','.join('?' for _ in columns)})",
                        [tuple(self.number(value) for value in row) for row in rows],
                    )
                    connection.commit()
                    return self.query(connection, args)
            offset, limit = args.get("offset", 0), args.get("limit", 100)
            return {
                "columns": columns,
                "rows": rows[offset : offset + limit],
                "total_rows": len(rows),
                "offset": offset,
            }
        if name == "table.write":
            return self.write_table(args)
        if name == "database.query":
            path = self.source(args["path"], 100_000_000)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
                return self.query(connection, args)
        if name == "document.read":
            return self.read_document(args)
        if name == "document.create":
            return self.create_document(args)
        if name == "archive.pack":
            return self.pack(args)
        if name == "archive.unpack":
            return self.unpack(args)
        if name == "hash.compute":
            if ("path" in args) == ("text" in args):
                raise ValueError("Supply exactly one of path or text")
            raw = (
                self.source(args["path"], 100_000_000).read_bytes()
                if "path" in args
                else args["text"].encode("utf-8")
            )
            algorithm = args.get("algorithm", "sha256")
            return {
                "algorithm": algorithm,
                "digest": hashlib.new(algorithm, raw).hexdigest(),
                "bytes": len(raw),
            }
        raise ValueError("Unsupported local toolkit")

    def search(self, args):
        root = self.tools.workspace(self.task)
        path = self.path(args["path"]) if args.get("path") else root
        candidates = [path] if path.is_file() else path.rglob("*")
        query = args["query"] if args.get("case_sensitive") else args["query"].casefold()
        matches, scanned, size = [], 0, 0
        truncated = False
        for candidate in candidates:
            relative = candidate.relative_to(root)
            if any(part.startswith(".") for part in relative.parts) or not candidate.is_file():
                continue
            candidate = self.path(str(relative))
            if candidate.stat().st_size > 2_000_000:
                truncated = True
                continue
            scanned += 1
            size += candidate.stat().st_size
            if scanned > 1000 or size > 40_000_000:
                truncated = True
                break
            try:
                lines = candidate.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                continue
            for index, line in enumerate(lines, 1):
                if query in (line if args.get("case_sensitive") else line.casefold()):
                    matches.append({"path": str(relative), "line": index, "text": line[:1000]})
                    if len(matches) >= args.get("limit", 100):
                        return {"matches": matches, "scanned_files": scanned, "truncated": True}
        return {"matches": matches, "scanned_files": scanned, "truncated": truncated}

    @staticmethod
    def zip_check(archive):
        if len(archive.infolist()) > 2000 or sum(item.file_size for item in archive.infolist()) > 40_000_000:
            raise ValueError("Archive exceeds 2000 members or 40 MB uncompressed")

    def table(self, args):
        path = self.source(args["path"])
        if path.suffix.lower() == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = []
                for row in csv.reader(stream):
                    if len(row) > 200 or (len(rows) + 1) * len(row) > 200000:
                        raise ValueError("Table exceeds 200 columns or 200000 cells")
                    rows.append(row)
                    if len(rows) > 20001:
                        raise ValueError("Table exceeds 20000 rows; split the input first")
        elif path.suffix.lower() == ".xlsx":
            from openpyxl import load_workbook

            with zipfile.ZipFile(path) as archive:
                self.zip_check(archive)
            book = load_workbook(path, read_only=True, data_only=True)
            try:
                sheet = book[args["sheet"]] if args.get("sheet") else book.active
                if sheet.max_column and sheet.max_column > 200:
                    raise ValueError("Table exceeds 200 columns")
                rows = []
                for row in sheet.iter_rows(values_only=True):
                    if (len(rows) + 1) * len(row) > 200000:
                        raise ValueError("Table exceeds 200000 cells")
                    rows.append(
                        [value.isoformat() if hasattr(value, "isoformat") else value for value in row]
                    )
                    if len(rows) > 20001:
                        raise ValueError("Table exceeds 20000 rows; split the input first")
            finally:
                book.close()
        else:
            raise ValueError("Table format must be CSV or XLSX")
        if not rows:
            raise ValueError("Table must contain a header row")
        columns = [str(value) if value is not None else "" for value in rows[0]]
        self.columns(columns)
        if any(len(row) > len(columns) for row in rows[1:]):
            raise ValueError("Rows cannot have more values than the header")
        return columns, [row + [None] * (len(columns) - len(row)) for row in rows[1:]]

    @staticmethod
    def columns(columns):
        if not 1 <= len(columns) <= 200 or any(not column or len(column) > 200 for column in columns):
            raise ValueError("Table requires 1..200 nonempty column names of at most 200 characters")
        if len({column.casefold() for column in columns}) != len(columns):
            raise ValueError("Column names must be unique, ignoring case")

    @staticmethod
    def number(value):
        if isinstance(value, str) and re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?", value):
            number = float(value) if "." in value else int(value)
            if isinstance(number, int) and not -(2**63) <= number < 2**63:
                return value
            return number if math.isfinite(number) else value
        return value

    @staticmethod
    def query(connection, args):
        connection.execute("PRAGMA query_only=ON")
        if hasattr(connection, "setlimit"):
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)
            connection.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 100)
        deadline = time.monotonic() + 1
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)

        def authorize(action, first, second, database, trigger):
            allowed = {
                sqlite3.SQLITE_SELECT,
                sqlite3.SQLITE_READ,
                sqlite3.SQLITE_FUNCTION,
                sqlite3.SQLITE_RECURSIVE,
            }
            if action not in allowed or (
                action == sqlite3.SQLITE_FUNCTION
                and str(second).lower() in {"load_extension", "readfile", "writefile"}
            ):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        try:
            cursor = connection.execute(args["sql"], args.get("parameters", []))
            limit = args.get("limit", 100)
            rows, size = [], 0
            for _ in range(limit + 1):
                row = cursor.fetchone()
                if row is None:
                    break
                converted = [value.hex() if isinstance(value, bytes) else value for value in row]
                size += len(json.dumps(converted, ensure_ascii=False).encode())
                if size > 5_000_000:
                    raise ValueError("SQL result exceeds 5 MB; select fewer rows or smaller values")
                rows.append(converted)
            return {
                "columns": [field[0] for field in cursor.description or []],
                "rows": rows[:limit],
                "truncated": len(rows) > limit,
            }
        except sqlite3.Error as error:
            raise ValueError(f"Read-only SQL query failed: {error}") from error

    def write_table(self, args):
        self.columns(args["columns"])
        if len(args["rows"]) * len(args["columns"]) > 200000:
            raise ValueError("Table exceeds 200000 cells")
        if any(len(row) != len(args["columns"]) for row in args["rows"]):
            raise ValueError("Each row must have exactly one value per column")
        if len(json.dumps(args, ensure_ascii=False).encode()) > 5_000_000:
            raise ValueError("Table write input exceeds 5 MB")
        path = self.target(args["path"], args.get("overwrite", False))
        if path.suffix.lower() == ".csv":
            output = io.StringIO(newline="")
            csv.writer(output).writerows([args["columns"], *args["rows"]])
            self.save(path, output.getvalue().encode("utf-8-sig"))
        elif path.suffix.lower() == ".xlsx":
            from openpyxl import Workbook
            from openpyxl.cell import WriteOnlyCell

            book = Workbook(write_only=True)
            sheet = book.create_sheet("data")
            for row in [args["columns"], *args["rows"]]:
                cells = []
                for value in row:
                    if isinstance(value, str) and len(value) > 32767:
                        raise ValueError("Excel text cells cannot exceed 32767 characters")
                    cell = WriteOnlyCell(sheet, value=value)
                    if isinstance(value, str):
                        cell.data_type = "s"
                    cells.append(cell)
                sheet.append(cells)
            output = io.BytesIO()
            book.save(output)
            book.close()
            self.save(path, output.getvalue())
        else:
            raise ValueError("Output table format must be CSV or XLSX")
        return {**self.result(path), "rows": len(args["rows"]), "columns": len(args["columns"])}

    def read_document(self, args):
        path = self.source(args["path"])
        metadata = {}
        if path.suffix.lower() == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(path)
            start = args.get("start_page", 1) - 1
            if start >= len(reader.pages):
                raise ValueError("Requested page is outside this PDF")
            text = "\n\n".join(
                page.extract_text() or "" for page in reader.pages[start : start + args.get("max_pages", 5)]
            )
            metadata = {
                "total_pages": len(reader.pages),
                "start_page": start + 1,
                "next_page": min(len(reader.pages) + 1, start + args.get("max_pages", 5) + 1),
            }
        elif path.suffix.lower() == ".docx":
            from docx import Document

            with zipfile.ZipFile(path) as archive:
                self.zip_check(archive)
            document = Document(path)
            text = "\n".join(
                [paragraph.text for paragraph in document.paragraphs]
                + [
                    " | ".join(cell.text for cell in row.cells)
                    for table in document.tables
                    for row in table.rows
                ]
            )
        elif path.suffix.lower() in {".txt", ".md", ".csv"}:
            text = path.read_text(encoding="utf-8-sig")
        else:
            raise ValueError("Supported document formats: PDF, DOCX, TXT, MD, CSV")
        offset, limit = args.get("offset", 0), args.get("limit", 10000)
        return {
            "text": text[offset : offset + limit],
            "offset": offset,
            "next_offset": min(len(text), offset + limit),
            "total_characters": len(text),
            **metadata,
        }

    def create_document(self, args):
        if sum(len(section["text"]) for section in args["sections"]) > 200000:
            raise ValueError("Document content exceeds 200000 characters")
        path = self.target(args["path"], args.get("overwrite", False))
        output = io.BytesIO()
        if path.suffix.lower() == ".docx":
            from docx import Document

            document = Document()
            if args.get("title"):
                document.add_heading(args["title"], 0)
            for section in args["sections"]:
                if section.get("heading"):
                    document.add_heading(section["heading"], 1)
                for paragraph in section["text"].split("\n"):
                    document.add_paragraph(paragraph)
            document.save(output)
        elif path.suffix.lower() == ".pdf":
            from reportlab.lib.styles import ParagraphStyle
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.cidfonts import UnicodeCIDFont
            from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
            normal = ParagraphStyle("body", fontName="STSong-Light", fontSize=11, leading=17, wordWrap="CJK")
            heading = ParagraphStyle("heading", parent=normal, fontSize=16, leading=23, spaceAfter=10)
            blocks = []
            if args.get("title"):
                blocks.append(Paragraph(escape(args["title"]), heading))
            for section in args["sections"]:
                if section.get("heading"):
                    blocks.append(Paragraph(escape(section["heading"]), heading))
                blocks.extend(
                    [Paragraph(escape(section["text"]).replace("\n", "<br/>"), normal), Spacer(1, 12)]
                )
            SimpleDocTemplate(output).build(blocks)
        else:
            raise ValueError("Output document format must be PDF or DOCX")
        self.save(path, output.getvalue())
        return self.result(path)

    def pack(self, args):
        target = self.target(args["path"], args.get("overwrite", False))
        files = {}
        for name in args["paths"]:
            source = self.path(name)
            for path in [source] if source.is_file() else source.rglob("*"):
                if path.is_file() and path != target:
                    relative = str(path.relative_to(self.tools.workspace(self.task)))
                    files[relative] = self.source(relative)
                    if len(files) > 2000:
                        raise ValueError("Archive exceeds 2000 files")
        if not files or sum(path.stat().st_size for path in files.values()) > 40_000_000:
            raise ValueError("Archive must contain files and be at most 40 MB uncompressed")
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for relative, path in files.items():
                archive.write(path, relative)
        self.save(target, output.getvalue())
        return {**self.result(target), "files": len(files)}

    def unpack(self, args):
        source = self.source(args["path"])
        destination = self.path(args["destination"])
        with zipfile.ZipFile(source) as archive:
            self.zip_check(archive)
            targets = []
            seen = set()
            for member in archive.infolist():
                relative = member.filename.replace("\\", "/")
                if (
                    PurePosixPath(relative).is_absolute()
                    or PureWindowsPath(relative).drive
                    or ".." in PurePosixPath(relative).parts
                    or stat.S_ISLNK(member.external_attr >> 16)
                ):
                    raise ValueError("Archive contains an unsafe member path or symbolic link")
                target = self.path(str(destination.relative_to(self.tools.workspace(self.task)) / relative))
                if target in seen or (target.exists() and not member.is_dir()):
                    raise ValueError("Archive contains duplicate paths or would overwrite files")
                seen.add(target)
                targets.append((member, target))
            for member, target in targets:
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as stream, target.open("xb") as output:
                        shutil.copyfileobj(stream, output, length=65536)
        return {
            "destination": args["destination"],
            "files": sum(not member.is_dir() for member, _ in targets),
        }
