"""Independent receiver application results after transport acceptance.

A receiver can attest to projecting the document index or to a separate
partner action. Neither statement executes actions in the originating ledger.
"""
from __future__ import annotations

import json
import re

from fastapi import Request

from .contracts import PlatformError, now_iso
from .external import ROOT, SELECT, _fact, digest, verify_signature
from .persistence import canonical_json

FIELDS = {"receipt_id", "result_id", "digest", "effect", "effect_digest", "outcome", "observed_version"}
SUMMARY = ("result_id", "receipt_id", "effect", "outcome", "observed_version", "created_at")


def _validate(body):
    if (set(body) != FIELDS | {"signature"}
            or not all(isinstance(body[k], str) for k in FIELDS - {"observed_version"})
            or not all(re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", body[k]) for k in ("receipt_id", "result_id"))
            or not all(re.fullmatch("[0-9a-f]{64}", body[k]) for k in ("digest", "effect_digest"))
            or body["effect"] not in {"metadata_index", "partner_record"}
            or body["outcome"] not in {"applied", "superseded", "rejected"}
            or type(body["observed_version"]) is not int or not 1 <= body["observed_version"] <= 2147483647):
        raise PlatformError(422, "INVALID_RESULT", "接收方处理结果格式无效")


def _subject(receivers, c, ctx, receiver, event_id):
    ref = ctx.tenant_id, receiver["id"], event_id
    row = c.execute(SELECT + " AND d.event_id=?", ref).fetchone()
    if not row or not receivers._permitted(c, ctx, receiver, row):
        raise PlatformError(404, "DELIVERY_MISSING", "事件不存在或不可访问")
    receipt = c.execute("""SELECT * FROM platform_receiver_acks
        WHERE tenant_id=? AND receiver_id=? AND event_id=? AND result_state='confirmed'""", ref).fetchone()
    if not receipt or row["state"] != "confirmed":
        raise PlatformError(409, "RECEIPT_REQUIRED", "接收方尚未签收该事件")
    fact = _fact(row, receiver["entity"])
    proof = json.loads(receipt["statement"])
    verify_signature(receiver["public_key"], receipt["signature"], receipt["statement"])
    expected = {"schema": "hive.receipt.v1", "receiver_id": receiver["id"], "event_id": event_id,
                "receipt_id": receipt["receipt_id"], "digest": digest(fact), "outcome": "accepted"}
    if any(proof.get(k) != v for k, v in expected.items()):
        raise PlatformError(409, "ACK_INCONSISTENT", "签收凭据与事件原文不符")
    return fact, receipt


def _statement(identifier, event_id, body):
    return {"schema": "hive.application.v1", "receiver_id": identifier, "event_id": event_id,
            **{k: body[k] for k in FIELDS}}


def _validate_binding(fact, receipt, body):
    version, observed = fact["source_version"], body["observed_version"]
    if (body["receipt_id"] != receipt["receipt_id"] or body["digest"] != digest(fact)
            or not (observed > version if body["outcome"] == "superseded" else observed == version)):
        raise PlatformError(409, "RESULT_MISMATCH", "处理结果与已签收的回执、摘要或业务版本不符")
    if body["outcome"] == "applied" and body["effect"] == "metadata_index":
        if body["effect_digest"] != digest(index_entry(fact)):
            raise PlatformError(409, "INDEX_MISMATCH", "索引处理摘要与已签收事件不符")


def index_entry(fact):
    return {**{k: fact[k] for k in ("tenant_id", "receiver_id", "entity", "resource_id", "source_version",
                                     "event_id", "topic")}, "deleted": fact["topic"] == fact["entity"] + ".deleted"}


def _successor(receivers, c, ctx, receiver, fact, body):
    """Require a separately signed applied result for the same document and effect."""
    later = c.execute(SELECT + """ AND d.state='confirmed' AND e.resource_id=? AND e.source_version=?""",
                      (fact["tenant_id"], fact["receiver_id"], fact["resource_id"], body["observed_version"])).fetchall()
    for candidate in later:
        if not receivers._permitted(c, ctx, receiver, candidate):
            continue
        bundle = _bundle(receivers, c, ctx, receiver, candidate["event_id"])
        if bundle["application"] is None:
            continue
        applied = json.loads(bundle["application"]["statement"])
        if (applied["outcome"] == "applied" and applied["effect"] == body["effect"]
                and applied["effect_digest"] == body["effect_digest"]):
            return bundle
    raise PlatformError(409, "NEWER_RESULT_REQUIRED", "请先回传同一单据较新版本的处理凭据", retryable=True)


def save_result(receivers, ctx, identifier, event_id, body):
    _validate(body)
    statement = canonical_json(_statement(identifier, event_id, body))
    ref = ctx.tenant_id, identifier
    with receivers.repo.transaction() as c:
        receiver = receivers._access(c, ctx, identifier)
        verify_signature(receiver["public_key"], body["signature"], statement)
        fact, receipt = _subject(receivers, c, ctx, receiver, event_id)
        _validate_binding(fact, receipt, body)
        prior = c.execute("""SELECT * FROM platform_receiver_results WHERE tenant_id=? AND receiver_id=?
            AND (event_id=? OR result_id=?)""", (*ref, event_id, body["result_id"])).fetchone()
        if prior:
            if statement != prior["statement"] or body["signature"] != prior["signature"]:
                raise PlatformError(409, "RESULT_REUSED", "该事件或处理凭据编号已有不同的最终结果")
            return {k: prior[k] for k in SUMMARY}
        if body["outcome"] == "superseded":
            _successor(receivers, c, ctx, receiver, fact, body)
        summary = {**{k: body[k] for k in SUMMARY[:-1]}, "created_at": now_iso()}
        c.execute("""INSERT INTO platform_receiver_results
            (tenant_id,receiver_id,event_id,result_id,receipt_id,effect,outcome,observed_version,created_at,statement,signature)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (*ref, event_id, *(summary[k] for k in SUMMARY), statement, body["signature"]))
        c.execute("""UPDATE platform_dispatch SET updated_at=? WHERE tenant_id=? AND receiver_id=? AND event_id=?""",
                  (summary["created_at"], *ref, event_id))
        return summary


def _bundle(receivers, c, ctx, receiver, event_id):
    identifier = receiver["id"]
    fact, receipt = _subject(receivers, c, ctx, receiver, event_id)
    result = c.execute("""SELECT * FROM platform_receiver_results WHERE tenant_id=? AND receiver_id=?
        AND event_id=?""", (ctx.tenant_id, identifier, event_id)).fetchone()
    if result:
        verify_signature(receiver["public_key"], result["signature"], result["statement"])
        proof = json.loads(result["statement"])
        if (set(proof) != FIELDS | {"schema", "event_id", "receiver_id"}
                or result["statement"] != canonical_json(_statement(identifier, event_id, proof))
                or any(result[k] != proof[k] for k in SUMMARY[:-1])):
            raise PlatformError(409, "RESULT_INCONSISTENT", "处理凭据与记录不符")
        _validate_binding(fact, receipt, proof)

    def signed(row):
        return None if row is None else {k: row[k] for k in ("statement", "signature", "created_at")}

    return {"event": fact, "public_key": receiver["public_key"], "algorithm": "Ed25519",
            "acceptance": signed(receipt), "application": signed(result)}


def evidence(receivers, ctx, identifier, event_id):
    with receivers.repo.read() as c:
        receiver = receivers._access(c, ctx, identifier, write=False)
        bundle = _bundle(receivers, c, ctx, receiver, event_id)
        if bundle["application"]:
            proof = json.loads(bundle["application"]["statement"])
            if proof["outcome"] == "superseded":
                # Always export one hop to an applied change, never an unbounded chain.
                bundle["superseded_by"] = _successor(receivers, c, ctx, receiver, bundle["event"], proof)
        return bundle


def install_result_routes(router, receivers, context):
    path = ROOT + "/{identifier}/events/{event_id}"

    @router.post(path + "/result")
    def application_result(request: Request, identifier: str, event_id: str, body: dict):
        return save_result(receivers, context(request), identifier, event_id, body)

    @router.get(path + "/evidence")
    def delivery_evidence(request: Request, identifier: str, event_id: str):
        return evidence(receivers, context(request), identifier, event_id)

