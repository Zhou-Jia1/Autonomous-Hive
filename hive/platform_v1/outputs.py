"""Read-only CSV / print projections. Audit generation, never claim physical delivery."""
from __future__ import annotations

import csv
from hashlib import sha256
from io import StringIO
import re
from tempfile import SpooledTemporaryFile
import unicodedata
from urllib.parse import quote

from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from .authorization import ReadPermissions
from .contracts import PlatformError
from .persistence import stable_id
from .record_views import RecordView
from .records import today
from .validation import NUMERIC_TYPES

OUTPUTS = "record_output_manifests"


def _rights(scope):
    # A role or department can be changed while a long report is being built.
    # Revalidate the complete read plan in the audit transaction before release.
    return stable_id({k: v for k, v in scope.eff.items() if k != "ctx"}, sorted(scope.companies),
                     sorted(scope.departments), sorted(scope.projects), today())


def _audit(records, ctx, entity, action, count, permissions, digest, **meta):
    with records.repo.transaction() as c:
        scope = ReadPermissions(records.authorization, ctx, c)
        scope.require(entity + ":read")
        scope.require(entity + ":" + action)
        if permissions != _rights(scope):
            raise PlatformError(409, "OUTPUT_SCOPE_CHANGED", "任职或数据权限已变化，请刷新后重新生成")
        info = {"entity": entity, "action": action, "count": count, "assignment_id": ctx.assignment_id}
        source = records.repo.insert(c, OUTPUTS, ctx.tenant_id,
            {**info, **meta, "sha256": digest}, owner_id=ctx.user_id,
            company_id=ctx.company_id, dept_id=ctx.dept_id)
        records.repo.append_event(c, ctx.tenant_id, ctx.user_id, "platform.records.output", source["id"],
            {**info, "manifest_id": source["id"]}, company_id=ctx.company_id, dept_id=ctx.dept_id)
        return source["id"]


def _text(value):
    if value is None:
        return ""
    if isinstance(value, list):
        value = "、".join(str(x) for x in value)
    elif isinstance(value, bool):
        value = "是" if value else "否"
    value = str(value)
    # Keep untrusted cell text literal, including values starting with a tab,
    # a format marker or a full-width formula operator. Quoting alone is not sufficient.
    lead = unicodedata.normalize("NFKC", value).lstrip()
    lead = "".join(c for c in lead if unicodedata.category(c) not in {"Cf", "Cc"}).lstrip()
    return "'" + value if lead.startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")) else value


def _cell(row, field):
    key = field["key"]
    value = row.get(key)
    if value is None:
        return ""
    if row["_access"][key] == "mask":
        return _text(value)
    if field["type"] == "ref":
        return _text(row["_titles"].get(key, "受限记录"))
    if field["type"] in NUMERIC_TYPES:
        # Numeric data is normalized at write time. Only signed decimal
        # literals may bypass the plain-text prefix.
        if re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", str(value)):
            return str(value)
    if field.get("options"):
        labels = {x["value"]: x["label"] for x in field["options"]}
        value = [labels.get(x, x) for x in value] if isinstance(value, list) else labels.get(value, value)
    return _text(value)


class CsvOutput:
    def __init__(self, download):
        self.download = download
        self.file = SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b")
        self.hash = sha256()
        self.masked, self.fields = [], []

    def _line(self, values):
        buf = StringIO(newline="")
        csv.writer(buf, quoting=csv.QUOTE_ALL).writerow(values)
        data = (b"\xef\xbb\xbf" if not self.file.tell() else b"") + buf.getvalue().encode("utf-8")
        self.file.write(data)
        self.hash.update(data)

    def begin(self, scope, defn):
        self.rights = _rights(scope)
        self.filename = f"{defn['name']}-{today()}.csv"
        self.states = defn.get("lifecycle", {}).get("states", {})
        for field in defn["fields"]:
            access = scope.auth.field_access(scope.ctx, defn, field, eff=scope.eff)
            if access == "none" or field.get("sensitive") == "credential" or field["type"] == "json":
                continue
            if access == "mask":
                self.masked.append(field["key"])
            self.fields.append(field)
        self._line(["编号/标题", "状态", *(_text(f["label"]) for f in self.fields)])

    def write(self, row):
        state = self.states.get(row["state"], {}).get("label", "生效" if row["state"] == "active" else row["state"])
        allowed = {f["key"] for f in self.fields if f["key"] not in self.masked}
        title = row["_title"] if any(str(row.get(k, "")) == row["_title"] for k in allowed) else row["id"]
        self._line([_text(title), _text(state), *(_cell(row, field) for field in self.fields)])

    def chunks(self):
        try:
            while data := self.file.read(65536):
                yield data
        finally:
            self.file.close()


def export_csv(records, ctx, entity, query, download):
    export = CsvOutput(download)
    try:
        stats = records.list(ctx, entity, query, export=export)
        audit_id = _audit(records, ctx, entity, "export", stats["rows"], export.rights, export.hash.hexdigest(),
                          fields=[f["key"] for f in export.fields], masked=export.masked, filters_digest=stable_id(query))
        length = export.file.tell()
        export.file.seek(0)
        headers = {"Cache-Control": "no-store", "X-Output-Id": audit_id}
        if not download:
            content = export.file.read().decode()
            export.file.close()
            return JSONResponse({**stats, "filename": export.filename, "masked": export.masked,
                                 "content": content, "truncated": stats["rows"] < stats["total"]}, headers=headers)
        headers.update({"Content-Disposition": "attachment; filename*=UTF-8''" + quote(export.filename, safe=""),
                        "Content-Length": str(length), "X-Export-Rows": str(stats["rows"]),
                        "X-Export-Masked": quote(",".join(export.masked)), "X-Content-Type-Options": "nosniff"})
        return StreamingResponse(export.chunks(), headers=headers, media_type="text/csv",
                                 background=BackgroundTask(export.file.close))
    except BaseException:
        export.file.close()
        raise


def print_preview(records, ctx, entity, body):
    ids = body.get("ids")
    if (set(body) != {"ids"} or not isinstance(ids, list) or not 1 <= len(ids) <= 200
            or not all(isinstance(i, str) and 1 <= len(i) <= 200 for i in ids) or len(set(ids)) != len(ids)):
        raise PlatformError(422, "PRINT_SELECTION", "请选择当前页中不重复的单据")
    definition = records._definition(entity)
    with records.repo.read() as c:
        view = RecordView(records, c, ctx, definition)
        view.scope.require(entity + ":read")
        view.scope.require(entity + ":print")
        rights = _rights(view.scope)
        found = records.repo.get_many(c, records.collection(entity), ctx.tenant_id, ids)
        if any(i not in found or not view.scope.visible(found[i]) or not view.scope.visible(found[i], "print") for i in ids):
            raise PlatformError(404, "PRINT_MISSING", "包含不存在或当前任职无法打印的单据")
        page = view.page([found[i] for i in ids], enrich=True, detail=True, references_only=True)
        keys = {f["key"] for f in definition["fields"] if f.get("list") and f.get("sensitive") != "credential"}
        line_keys = {f["key"] for f in (definition.get("lines") or {}).get("fields", [])
                     if f.get("sensitive") != "credential"}
        sheets = []
        for row in page:
            data = {k: row[k] for k in keys | {"id", "state", "version", "_access"} if k in row}
            data["lines"] = [{k: v for k, v in line.items() if k in line_keys} for line in row.get("lines", [])]
            data["_titles"] = view._titles(data, True)
            sheets.append(data)
    manifest = _audit(records, ctx, entity, "print", len(sheets), rights, stable_id(sheets),
                      versions={r["id"]: r["version"] for r in sheets})
    return JSONResponse({"items": sheets, "manifest_id": manifest}, headers={"Cache-Control": "no-store"})

