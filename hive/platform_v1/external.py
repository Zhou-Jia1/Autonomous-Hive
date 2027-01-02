"""Pull-only business event notifications with independent signed acknowledgements.

No private keys or destination URLs are accepted by the platform. The receiver
persists a unique event first, then signs the exact lease and message digest.
"""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
import time
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import Body, Query, Request, Response

from . import catalog
from .authorization import ReadPermissions
from .contracts import PlatformError, now_iso
from .persistence import canonical_json, stable_id

ROOT = "/integrations/receivers"
MANAGE = "ext.integration:update"
READ = "ext.integration:read"
MAX_ATTEMPTS = 6
LEASE = 90
CLAIM_REPLAY_SECONDS = 86400
CLAIM_SCAN_PAGES = 4
CLAIM_SCAN_SIZE = 100
SELECT = """SELECT d.*,e.topic,e.resource_id,e.source_version,e.company_id,e.dept_id
    FROM platform_dispatch d JOIN platform_events e ON e.tenant_id=d.tenant_id AND e.event_id=d.event_id
    WHERE d.tenant_id=? AND d.receiver_id=?"""


def digest(data):
    return hashlib.sha256(canonical_json(data).encode()).hexdigest()


def verify_signature(public_key, signature, statement):
    try:
        Ed25519PublicKey.from_public_bytes(_decode(public_key, 32)).verify(
            _decode(signature, 64), statement.encode())
    except InvalidSignature:
        raise PlatformError(403, "INVALID_SIGNATURE", "接收方回执签名校验失败") from None


def _decode(value, size):
    try:
        if not isinstance(value, str) or len(value) > 128:
            raise ValueError
        binary = base64.b64decode(value, validate=True)
        if len(binary) != size or base64.b64encode(binary).decode() != value:
            raise ValueError
        return binary
    except ValueError:
        raise PlatformError(422, "SIGNATURE_FORMAT", "请使用标准 Base64 编码的 Ed25519 公钥或签名") from None


def _summary(row):
    return {**{key: row[key] for key in ("id", "label", "entity", "created_at", "disabled_at")},
            "active": bool(row["active"]), "key_fingerprint": hashlib.sha256(_decode(row["public_key"], 32)).hexdigest()}


def _fact(row, entity):
    return {"schema": "hive.document.v1", "entity": entity,
            **{k: row[k] for k in ("tenant_id", "company_id", "dept_id", "receiver_id", "event_id", "topic",
                                   "resource_id", "source_version", "created_at")}}


def _message(row, entity, challenge, until):
    data = _fact(row, entity)
    return {"event": data, "digest": digest(data), "challenge": challenge, "lease_until": until,
            "idempotency_key": stable_id(row["tenant_id"], row["receiver_id"], row["event_id"])}


def _validate_registration(body):
    if set(body) != {"label", "entity", "public_key"} or not all(isinstance(v, str) for v in body.values()):
        raise PlatformError(422, "REGISTRATION", "请填写接收方名称、业务对象和公钥")
    if not 1 <= len(body["label"].strip()) <= 80 or not body["label"].isprintable():
        raise PlatformError(422, "LABEL", "接收方名称须为 1 至 80 个可见字符")
    catalog.definition(body["entity"])
    public = _decode(body["public_key"], 32)
    if public in {bytes(32), b"\x01" + bytes(31)}:
        raise PlatformError(422, "PUBLIC_KEY", "接收方公钥无效")
    Ed25519PublicKey.from_public_bytes(public)


class Receivers:
    def __init__(self, services):
        self.repo, self.auth, self.records = services.repo, services.authorization, services.records

    def _clock(self, c):
        if hasattr(self.repo.store, "pool"):
            return float(c.execute("SELECT EXTRACT(EPOCH FROM clock_timestamp())").fetchone()[0])
        return time.time()

    def register(self, c, ctx, body):
        self.auth.require(ctx, body["entity"] + ":read", c=c)
        self.repo.receiver_scope(c, ctx.tenant_id, ctx.company_id, ctx.dept_id, body["entity"], changing=True)
        row = {"id": uuid.uuid4().hex, "entity": body["entity"], "label": body["label"].strip(),
               "public_key": body["public_key"], "created_at": now_iso(), "active": 1, "disabled_at": None}
        c.execute("""INSERT INTO platform_receivers
            (tenant_id,id,owner_id,company_id,dept_id,assignment_id,label,entity,public_key,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (ctx.tenant_id, row["id"], ctx.user_id, ctx.company_id, ctx.dept_id, ctx.assignment_id,
             row["label"], row["entity"], row["public_key"], row["created_at"]))
        return _summary(row)

    def _access(self, c, ctx, identifier, *, write=True, disabling=False):
        self.auth.require(ctx, MANAGE if write else READ, c=c)
        if write:
            self.repo.lock(c, ctx.tenant_id, "receiver:" + identifier)
        row = c.execute("""SELECT * FROM platform_receivers WHERE tenant_id=? AND id=? AND owner_id=?
            AND company_id=? AND dept_id=? AND assignment_id=?""",
            (ctx.tenant_id, identifier, ctx.user_id, ctx.company_id, ctx.dept_id, ctx.assignment_id)).fetchone()
        if not row:
            raise PlatformError(404, "RECEIVER_MISSING", "接收方不存在或不可访问")
        if write and not row["active"] and not disabling:
            raise PlatformError(409, "RECEIVER_DISABLED", "接收方已停用")
        if not disabling:
            self.auth.require(ctx, row["entity"] + ":read", c=c)
        return row

    def list(self, ctx):
        with self.repo.read() as c:
            self.auth.require(ctx, READ, c=c)
            rows = c.execute("""SELECT * FROM platform_receivers WHERE tenant_id=? AND owner_id=?
                AND company_id=? AND dept_id=? AND assignment_id=? ORDER BY created_at DESC,id""",
                (ctx.tenant_id, ctx.user_id, ctx.company_id, ctx.dept_id, ctx.assignment_id))
            return [_summary(r) for r in rows]

    def _batch_permissions(self, c, ctx, receiver, rows, *, scope=None):
        scope = scope or ReadPermissions(self.auth, ctx, c)
        sources = self.repo.get_many(c, self.records.collection(receiver["entity"]), ctx.tenant_id,
                                     (r["resource_id"] for r in rows))
        return {r["event_id"] for r in rows
                if self._permitted(c, ctx, receiver, r, batch=(scope, sources))}

    def _permitted(self, c, ctx, receiver, row, *, batch=None):
        if batch:
            scope, sources = batch
            record = sources.get(row["resource_id"])
        else:
            record = self.repo.get(c, self.records.collection(receiver["entity"]), ctx.tenant_id,
                                   row["resource_id"], missing_ok=True)
        if not record or record["dept_id"] != ctx.dept_id or record["company_id"] != ctx.company_id:
            return False
        # Deletion tombstones are visible only to someone still allowed to read
        # the source, and contain no original field values.
        if record.get("deleted_at") and row["topic"] != receiver["entity"] + ".deleted":
            return False
        if batch:
            return self.auth._visible(scope.eff, record, "read", c=c, index=scope)
        return self.auth.visible(ctx, record, c=c)

    def disable(self, c, ctx, identifier):
        receiver = self._access(c, ctx, identifier, disabling=True)
        if receiver["active"]:
            self.repo.receiver_scope(c, ctx.tenant_id, ctx.company_id, ctx.dept_id, receiver["entity"], changing=True)
            stamp = now_iso()
            c.execute("UPDATE platform_receivers SET active=0,disabled_at=? WHERE tenant_id=? AND id=?",
                      (stamp, ctx.tenant_id, identifier))
            c.execute("""UPDATE platform_dispatch SET state='cancelled',updated_at=?,challenge=NULL
                WHERE tenant_id=? AND receiver_id=? AND state IN ('pending','claimed','retry')""",
                (stamp, ctx.tenant_id, identifier))
        return {"id": identifier, "active": False}

    def _available(self, c, ctx, receiver, now, stamp, limit):
        """Skip inaccessible revisions without letting a tombstone starve its own delivery."""
        ref = ctx.tenant_id, receiver["id"]
        found = 0
        for _ in range(CLAIM_SCAN_PAGES):
            rows = c.execute(SELECT + """ AND d.state IN ('pending','retry','claimed') AND d.due<=?
                ORDER BY d.created_at,d.event_id LIMIT ?""", (*ref, now, CLAIM_SCAN_SIZE)).fetchall()
            permitted = self._batch_permissions(c, ctx, receiver, rows)
            for row in rows:
                if row["event_id"] not in permitted:
                    c.execute("""UPDATE platform_dispatch SET state='blocked',challenge=NULL,updated_at=?
                        WHERE tenant_id=? AND receiver_id=? AND event_id=?""", (stamp, *ref, row["event_id"]))
                    continue
                yield row
                found += 1
                if found == limit:
                    return
            if len(rows) < CLAIM_SCAN_SIZE:
                return

    def claim(self, ctx, identifier, key, limit, *, progress=None):
        if not isinstance(key, str) or not 1 <= len(key.strip()) <= 200:
            raise PlatformError(422, "IDEMPOTENCY_REQUIRED", "领取请求须提供独立的 Idempotency-Key")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise PlatformError(422, "CLAIM_LIMIT", "单次领取条数须为 1 到 50")
        ref, batch = (ctx.tenant_id, identifier), stable_id(ctx.user_id, identifier, key)
        with self.repo.transaction() as c:
            receiver = self._access(c, ctx, identifier)
            now, stamp = self._clock(c), now_iso()
            def finish(items):
                if not items and progress is not None:
                    progress["deferred"] = c.execute("""SELECT 1 FROM platform_dispatch WHERE tenant_id=?
                        AND receiver_id=? AND state IN ('pending','retry','claimed') AND due<=? LIMIT 1""",
                        (*ref, now)).fetchone() is not None
                return items
            # Remember even an empty claim. An expired lease, redrive or
            # another consumer may overwrite all the original dispatch rows.
            c.execute("""DELETE FROM platform_receiver_claims
                WHERE tenant_id=? AND receiver_id=? AND expires_at<=?""", (*ref, now))
            request = c.execute("""SELECT claim_limit FROM platform_receiver_claims
                WHERE tenant_id=? AND receiver_id=? AND batch_id=?""", (*ref, batch)).fetchone()
            if request:
                if request["claim_limit"] != limit:
                    raise PlatformError(409, "CLAIM_CONFLICT", "同一领取请求不能改变批量大小")
                previous = c.execute(SELECT + " AND d.claim_key=? ORDER BY d.created_at,d.event_id",
                                     (*ref, batch)).fetchall()
                permitted = self._batch_permissions(c, ctx, receiver, previous)
                return finish([_message(r, receiver["entity"], r["challenge"], r["due"]) for r in previous
                        if r["state"] == "claimed" and r["due"] > now and r["event_id"] in permitted])
            c.execute("""INSERT INTO platform_receiver_claims
                         (tenant_id,receiver_id,batch_id,claim_limit,expires_at) VALUES(?,?,?,?,?)""",
                      (*ref, batch, limit, now + CLAIM_REPLAY_SECONDS))
            c.execute("""UPDATE platform_dispatch SET state='dead',challenge=NULL,updated_at=?
                         WHERE tenant_id=? AND receiver_id=? AND state='claimed' AND due<=? AND attempts>=?""",
                      (stamp, *ref, now, MAX_ATTEMPTS))
            result = []
            for row in self._available(c, ctx, receiver, now, stamp, limit):
                challenge = secrets.token_hex(32)
                until = now + LEASE
                c.execute("""UPDATE platform_dispatch SET state='claimed',attempts=attempts+1,due=?,challenge=?,
                             claim_key=?,claim_limit=?,updated_at=? WHERE tenant_id=? AND receiver_id=? AND event_id=?""",
                          (until, challenge, batch, limit, stamp, *ref, row["event_id"]))
                result.append(_message(row, receiver["entity"], challenge, until))
            return finish(result)

    def acknowledge(self, ctx, identifier, event_id, body):
        if (set(body) != {"receipt_id", "outcome", "challenge", "digest", "signature"}
                or not all(isinstance(v, str) for v in body.values())
                or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", body["receipt_id"])
                or body["outcome"] not in {"accepted", "retry", "rejected"}
                or not all(re.fullmatch("[0-9a-f]{64}", body[k]) for k in ("challenge", "digest"))):
            raise PlatformError(422, "INVALID_ACK", "回执内容无效")
        statement = canonical_json({"schema": "hive.receipt.v1", "receiver_id": identifier,
                                    "event_id": event_id, **{k: v for k, v in body.items() if k != "signature"}})
        ref = ctx.tenant_id, identifier
        receipt_id = body["receipt_id"]
        with self.repo.transaction() as c:
            receiver = self._access(c, ctx, identifier)
            verify_signature(receiver["public_key"], body["signature"], statement)
            row = c.execute(SELECT + " AND d.event_id=?", (*ref, event_id)).fetchone()
            if not row or not self._permitted(c, ctx, receiver, row):
                raise PlatformError(404, "DELIVERY_MISSING", "事件不存在或不可访问")
            prior = c.execute("""SELECT * FROM platform_receiver_acks
                WHERE tenant_id=? AND receiver_id=? AND receipt_id=?""", (*ref, receipt_id)).fetchone()
            if prior:
                if statement != prior["statement"] or body["signature"] != prior["signature"]:
                    raise PlatformError(409, "RECEIPT_REUSED", "该接收方回执编号已绑定其他确认内容")
                state, stamp = prior["result_state"], prior["created_at"]
            else:
                now, stamp = self._clock(c), now_iso()
                if (row["state"] != "claimed" or row["due"] <= now or row["challenge"] != body["challenge"]
                        or digest(_fact(row, receiver["entity"])) != body["digest"]):
                    raise PlatformError(409, "STALE_ACK", "领取凭据已过期或与事件不符，请重新领取")
                state = {"accepted": "confirmed", "retry": "retry", "rejected": "dead"}[body["outcome"]]
                if state == "retry" and row["attempts"] >= MAX_ATTEMPTS:
                    state = "dead"
                retry_at = now + min(3600, 5 * 2 ** row["attempts"]) if state == "retry" else 0
                c.execute("""INSERT INTO platform_receiver_acks
                    (tenant_id,receiver_id,event_id,receipt_id,statement,signature,result_state,created_at)
                    VALUES (?,?,?,?,?,?,?,?)""", (*ref, event_id, receipt_id, statement, body["signature"], state, stamp))
                c.execute("""UPDATE platform_dispatch SET state=?,due=?,challenge=NULL,updated_at=?
                    WHERE tenant_id=? AND receiver_id=? AND event_id=?""", (state, retry_at, stamp, *ref, event_id))
            return {"event_id": event_id, "receipt_id": receipt_id, "state": state, "received_at": stamp}

    def redrive(self, c, ctx, identifier, event_id):
        receiver = self._access(c, ctx, identifier)
        ref = ctx.tenant_id, identifier, event_id
        row = c.execute(SELECT + " AND d.event_id=?", ref).fetchone()
        if not row or not self._permitted(c, ctx, receiver, row):
            raise PlatformError(404, "DELIVERY_MISSING", "事件不存在或不可访问")
        if row["state"] not in {"dead", "blocked"}:
            raise PlatformError(409, "NOT_REDRIVABLE", "仅允许重新投递已中止或权限受阻的事件")
        c.execute("""UPDATE platform_dispatch SET state='pending',attempts=0,due=0,challenge=NULL,
            claim_key=NULL,claim_limit=NULL,updated_at=? WHERE tenant_id=? AND receiver_id=? AND event_id=?""",
            (now_iso(), *ref))
        return {"event_id": event_id, "state": "pending"}

    def status(self, ctx, identifier, limit, offset, *, review=None):
        from .delivery_review import review_page
        from .external_results import SUMMARY
        with self.repo.read() as c:
            receiver = self._access(c, ctx, identifier, write=False)
            ref = ctx.tenant_id, identifier
            counts = {r["state"]: r["n"] for r in c.execute("""SELECT state,COUNT(*) AS n FROM platform_dispatch
                WHERE tenant_id=? AND receiver_id=? GROUP BY state""", ref)}
            if review is not None:
                rows, permitted, summary = review_page(self, c, ctx, receiver, review, limit, offset)
            else:
                summary = {}
                rows = c.execute(SELECT + " ORDER BY d.updated_at DESC,d.event_id LIMIT ? OFFSET ?",
                                 (*ref, limit, offset)).fetchall()
                permitted = self._batch_permissions(c, ctx, receiver, rows)
            receipts, results = {}, {}
            if permitted:
                ids = tuple(sorted(permitted))
                marks = ",".join("?" for _ in ids)
                for item in c.execute(f"""SELECT event_id,receipt_id,result_state,created_at FROM platform_receiver_acks
                        WHERE tenant_id=? AND receiver_id=? AND event_id IN ({marks})
                        ORDER BY created_at,receipt_id""", (*ref, *ids)):
                    receipts[item["event_id"]] = {k: item[k] for k in ("receipt_id", "result_state", "created_at")}
                for item in c.execute(f"""SELECT event_id,{",".join(SUMMARY)} FROM platform_receiver_results
                        WHERE tenant_id=? AND receiver_id=? AND event_id IN ({marks})""", (*ref, *ids)):
                    results[item["event_id"]] = {k: item[k] for k in SUMMARY}
            items = []
            for row in rows:
                item = {k: row[k] for k in ("state", "created_at", "updated_at", "attempts")}
                if row["event_id"] in permitted:
                    item.update(_fact(row, receiver["entity"]))
                    if row["event_id"] in receipts:
                        item["latest_receipt"] = receipts[row["event_id"]]
                    if row["event_id"] in results:
                        item["application"] = results[row["event_id"]]
                    if row["state"] in {"claimed", "retry"}:
                        item["due"] = row["due"]
                items.append(item)
            return {"receiver": _summary(receiver), "counts": counts, "items": items, "offset": offset, **summary}


def install_receiver_routes(router, services, context, command):
    receivers = Receivers(services)
    services.receivers = receivers
    from .external_results import install_result_routes
    install_result_routes(router, receivers, context)

    @router.get(ROOT)
    def list_receivers(request: Request):
        return receivers.list(context(request))

    @router.post(ROOT, status_code=201)
    def register_receiver(request: Request, body: dict):
        _validate_registration(body)
        return command(request, "receiver.register", body, MANAGE, lambda c, ctx: receivers.register(c, ctx, body),
                       before_replay=lambda c, ctx: services.authorization.require(ctx, body["entity"] + ":read", c=c))

    @router.get(ROOT + "/{identifier}")
    def receiver_status(request: Request, identifier: str, limit: int = Query(30, ge=1, le=100),
                        offset: int = Query(0, ge=0), review: str | None = None):
        return receivers.status(context(request), identifier, limit, offset, review=review)

    @router.post(ROOT + "/{identifier}/disable")
    def disable_receiver(request: Request, identifier: str):
        return command(request, "receiver.disable", {"id": identifier}, MANAGE,
                       lambda c, ctx: receivers.disable(c, ctx, identifier))

    @router.post(ROOT + "/{identifier}/claim")
    def claim_delivery(request: Request, response: Response, identifier: str, body: dict = Body(default={})):
        if set(body) - {"limit"}:
            raise PlatformError(422, "CLAIM_FIELDS", "领取请求仅接受 limit 字段")
        progress = {}
        items = receivers.claim(context(request), identifier, request.headers.get("idempotency-key"),
                                body.get("limit", 10), progress=progress)
        if progress.get("deferred"):
            response.headers["X-Hive-Claim-Deferred"] = "1"
        return items

    @router.post(ROOT + "/{identifier}/events/{event_id}/ack")
    def acknowledge_delivery(request: Request, identifier: str, event_id: str, body: dict):
        return receivers.acknowledge(context(request), identifier, event_id, body)

    @router.post(ROOT + "/{identifier}/events/{event_id}/redrive")
    def redrive_delivery(request: Request, identifier: str, event_id: str):
        return command(request, "receiver.redrive", {"id": identifier, "event_id": event_id}, MANAGE,
                       lambda c, ctx: receivers.redrive(c, ctx, identifier, event_id),
                       before_replay=lambda c, ctx: receivers._access(c, ctx, identifier))


