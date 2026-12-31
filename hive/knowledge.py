"""Durable document ingestion and permission-filtered lexical knowledge retrieval."""

import hashlib
import json
import time
import uuid
import zipfile
from pathlib import Path

from hive.materials import filename, save_upload
from hive.retrieval import terms
from hive.store import AccessError, ConflictError, NotFoundError
from hive.toolkits.local import LocalTools

EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".csv", ".xlsx", ".json"}


class SourceWorkspace:
    def __init__(self, directory):
        self.directory = directory.resolve()

    def workspace(self, task):
        return self.directory

    def scoped_path(self, task, relative):
        path = (self.directory / relative).resolve()
        if not path.is_relative_to(self.directory) or path == self.directory:
            raise ValueError("Source path is outside its document directory")
        return path


class Knowledge:
    def __init__(self, store, data_dir):
        self.store, self.data_dir = store, Path(data_dir).resolve()

    def upload(self, principal, name, stream, scope="private"):
        name = filename(name)
        if Path(name).suffix.lower() not in EXTENSIONS:
            raise ValueError("Knowledge supports PDF, DOCX, TXT, MD, CSV, XLSX and JSON")
        file_id = uuid.uuid4().hex
        path = self.data_dir / "knowledge" / principal.tenant_id / file_id / name
        metadata = save_upload(stream, path, 20_000_000)
        try:
            return self.store.create(
                "knowledge_sources",
                {
                    "name": name,
                    "file_id": file_id,
                    "status": "queued",
                    "lease_until": 0,
                    "error": None,
                    "chunk_count": 0,
                    **metadata,
                },
                principal,
                scope=scope,
            )
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    def path(self, source):
        directory = (self.data_dir / "knowledge" / source["tenant_id"]).resolve()
        path = (directory / source["file_id"] / filename(source["name"])).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise ValueError("Knowledge source file is unavailable")
        return path

    def list(self, principal):
        return self.store.query("knowledge_sources", principal, limit=5000, order_by=[("created_at", "desc")])

    def sections(self, source):
        path = self.path(source)
        if hashlib.sha256(path.read_bytes()).hexdigest() != source["sha256"]:
            raise ValueError("Knowledge source integrity check failed")
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(path)
            if len(reader.pages) > 500:
                raise ValueError("Split PDFs exceeding 500 pages into smaller sources")
            for number, page in enumerate(reader.pages, 1):
                yield page.extract_text() or "", number, f"Page {number}"
        elif suffix == ".docx":
            from docx import Document

            with zipfile.ZipFile(path) as archive:
                LocalTools.zip_check(archive)
            document = Document(path)
            for number, paragraph in enumerate(document.paragraphs, 1):
                if paragraph.text.strip():
                    yield paragraph.text, None, f"Paragraph {number}"
            for number, table in enumerate(document.tables, 1):
                yield (
                    "\n".join(" | ".join(cell.text for cell in row.cells) for row in table.rows),
                    None,
                    f"Table {number}",
                )
        elif suffix in {".csv", ".xlsx"}:
            local = LocalTools(SourceWorkspace(path.parent), {})
            columns, rows = local.table({"path": path.name})
            for offset in range(0, len(rows), 20):
                yield (
                    " | ".join(columns)
                    + "\n"
                    + "\n".join(
                        " | ".join(str(value) for value in row) for row in rows[offset : offset + 20]
                    ),
                    None,
                    f"Row {offset + 1}–{min(offset + 20, len(rows))}",
                )
        else:
            text = path.read_text(encoding="utf-8-sig")
            if suffix == ".json":
                text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
            yield text, None, "Full text"

    def extract(self, source):
        chunks, total = [], 0
        for text, page, label in self.sections(source):
            total += len(text)
            if total > 2_000_000:
                raise ValueError("Extracted text exceeds 2 million characters; split this source")
            text = text.strip()
            for offset in range(0, len(text), 1050):
                value = text[offset : offset + 1200]
                if not value.strip():
                    continue
                digest = hashlib.sha256(value.encode()).hexdigest()
                ordinal = len(chunks)
                chunks.append(
                    {
                        "id": hashlib.sha256(f"{source['id']}:{ordinal}:{digest}".encode()).hexdigest(),
                        "text": value,
                        "page": page,
                        "label": label,
                        "sha256": digest,
                        "ordinal": ordinal,
                    }
                )
        if not chunks:
            raise ValueError("No readable text was extracted; scanned documents may require OCR")
        return chunks

    def process_one(self, worker_id):
        candidates = self.store.query(
            "knowledge_sources",
            filters={"status": ("in", ["queued", "processing"]), "lease_until": ("lte", time.time())},
            active_owners=True,
            limit=100,
        )
        for source in candidates:
            if source.get("lease_until", 0) > time.time():
                continue
            try:
                user = self.store.principal(source["owner_id"])

                def claim(current):
                    if (
                        current["status"] not in {"queued", "processing"}
                        or current.get("lease_until", 0) > time.time()
                    ):
                        raise ConflictError("Ingestion is already claimed")
                    return {
                        "status": "processing",
                        "lease_until": time.time() + 180,
                        "ingestion_owner": worker_id,
                        "error": None,
                    }

                claimed = self.store.mutate("knowledge_sources", source["id"], user, claim)
            except (ConflictError, NotFoundError):
                continue
            try:
                chunks = self.extract(claimed)
                self.publish(user, claimed, chunks)
            except Exception as error:  # noqa: BLE001 - retain a recoverable ingestion job
                try:
                    self.store.update(
                        "knowledge_sources",
                        claimed["id"],
                        user,
                        {"status": "failed", "lease_until": 0, "error": str(error)[:1000]},
                        expected_version=claimed["version"],
                    )
                except (ConflictError, NotFoundError):
                    pass
            return True
        return False

    def publish(self, principal, source, chunks):
        with self.store._transaction() as connection:
            principal = self.store._admit(connection, principal)
            current = self.store._get(connection, "knowledge_sources", source["id"], principal, write=True)
            if current["version"] != source["version"] or current.get("ingestion_owner") != source.get(
                "ingestion_owner"
            ):
                raise ConflictError("Source changed during ingestion")
            connection.execute(
                "DELETE FROM knowledge_chunks WHERE tenant_id=? AND source_id=?",
                (source["tenant_id"], source["id"]),
            )
            for chunk in chunks:
                connection.execute(
                    "INSERT INTO knowledge_chunks(id,tenant_id,source_id,ordinal,text,page,label,sha256) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        chunk["id"],
                        source["tenant_id"],
                        source["id"],
                        chunk["ordinal"],
                        chunk["text"],
                        chunk["page"],
                        chunk["label"],
                        chunk["sha256"],
                    ),
                )
                features = sorted(terms(chunk["text"] + " " + source["name"]))
                for offset in range(0, len(features), 150):
                    batch = features[offset : offset + 150]
                    if batch:
                        connection.execute(
                            "INSERT INTO knowledge_terms(tenant_id,term,chunk_id) VALUES "
                            + ",".join("(?,?,?)" for _ in batch),
                            [value for term in batch for value in (source["tenant_id"], term, chunk["id"])],
                        )
            return self.store._update(
                connection,
                current,
                principal,
                {
                    "status": "ready",
                    "lease_until": 0,
                    "chunk_count": len(chunks),
                    "indexed_at": time.time(),
                    "error": None,
                },
            )

    def restrictions(self, principal, task):
        selected, seen, current = None, set(), task
        while current and current["id"] not in seen:
            seen.add(current["id"])
            if current.get("knowledge_source_ids") is not None:
                value = set(current["knowledge_source_ids"])
                selected = value if selected is None else selected & value
            current = (
                self.store.get("tasks", current["parent_id"], principal) if current.get("parent_id") else None
            )
        return selected

    def search(self, principal, query, limit=6, task=None, source_ids=None):
        if not 1 <= limit <= 10:
            raise ValueError("Knowledge search limit must be 1..10")
        features = sorted(terms(query))[:128]
        if not features:
            return []
        selected = self.restrictions(principal, task) if task else None
        if source_ids is not None:
            selected = set(source_ids) if selected is None else selected & set(source_ids)
        if selected is not None and not selected:
            return []
        clauses = [
            "d.kind='knowledge_sources'",
            "d.tenant_id=?",
            "(d.owner_id=? OR d.scope='team')",
            self.store._json_field("status") + "=?",
        ]
        values = [principal.tenant_id, principal.user_id, self.store._query_argument("ready", True)]
        if task and task["scope"] == "team":
            clauses.append("d.scope='team'")
        if selected is not None:
            clauses.append("d.id IN (" + ",".join("?" for _ in selected) + ")")
            values.extend(sorted(selected))
        sql = (
            "WITH matches AS (SELECT chunk_id,COUNT(*) AS overlap FROM knowledge_terms WHERE tenant_id=? AND term IN ("
            + ",".join("?" for _ in features)
            + ") GROUP BY chunk_id) SELECT c.*,matches.overlap,d.data,d.owner_id,d.scope FROM matches JOIN knowledge_chunks c ON c.id=matches.chunk_id JOIN documents d ON d.id=c.source_id AND d.tenant_id=c.tenant_id WHERE "
            + " AND ".join(clauses)
            + " ORDER BY matches.overlap DESC,c.source_id,c.ordinal LIMIT ?"
        )
        with self.store._connect() as connection:
            rows = connection.execute(sql, [principal.tenant_id, *features, *values, limit])
            return [self.chunk(row, json.loads(row["data"])["name"]) for row in rows]

    @staticmethod
    def chunk(row, name):
        if hashlib.sha256(row["text"].encode()).hexdigest() != row["sha256"]:
            raise ValueError("Knowledge excerpt integrity check failed")
        return {
            "id": row["id"],
            "source_id": row["source_id"],
            "name": name,
            "text": row["text"],
            "page": row["page"],
            "label": row["label"],
            "sha256": row["sha256"],
            "citation": f"knowledge:{row['source_id']}#{row['ordinal'] + 1}",
        }

    def read(self, principal, chunk_id, task=None):
        with self.store._connect() as connection:
            row = connection.execute(
                "SELECT * FROM knowledge_chunks WHERE id=? AND tenant_id=?", (chunk_id, principal.tenant_id)
            ).fetchone()
            if row is None:
                raise NotFoundError("Knowledge excerpt not found")
            source = self.store.get("knowledge_sources", row["source_id"], principal)
            if source["status"] != "ready":
                raise ValueError("Source is not currently indexed")
            selected = self.restrictions(principal, task) if task else None
            if (selected is not None and source["id"] not in selected) or (
                task and task["scope"] == "team" and source["scope"] != "team"
            ):
                raise AccessError("Knowledge source is outside this task's selected scope")
            if hashlib.sha256(row["text"].encode()).hexdigest() != row["sha256"]:
                raise ValueError("Knowledge excerpt integrity check failed")
            return self.chunk(row, source["name"])

    def retry(self, principal, source_id):
        def change(source):
            if source["status"] == "processing" and source.get("lease_until", 0) > time.time():
                raise ConflictError("This source is still processing")
            return {"status": "queued", "lease_until": 0, "error": None}

        return self.store.mutate("knowledge_sources", source_id, principal, change)

    def delete(self, principal, source_id):
        source = self.store.delete("knowledge_sources", source_id, principal)
        with self.store._transaction() as connection:
            from hive.identity import membership_guard

            # Metadata deletion was already admitted. Finish its bounded local
            # cleanup even if the account is suspended after that commit.
            membership_guard(self.store, connection, principal.tenant_id)
            connection.execute(
                "DELETE FROM knowledge_chunks WHERE tenant_id=? AND source_id=?",
                (source["tenant_id"], source["id"]),
            )
        try:
            self.path(source).unlink(missing_ok=True)
        except ValueError:
            pass
        return {"deleted": True}
