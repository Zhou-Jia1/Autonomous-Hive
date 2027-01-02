"""Standalone example receiver. No Hive backend imports, sessions only from the environment."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urlsplit
import uuid

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(value):
    return hashlib.sha256(encode(value)).hexdigest()


def public_key(key):
    return base64.b64encode(key.public_key().public_bytes_raw()).decode()


def signed_ack(key, message, receipt_id, outcome="accepted"):
    event = message["event"]
    unsigned = {"challenge": message["challenge"], "digest": message["digest"],
                "outcome": outcome, "receipt_id": receipt_id}
    statement = {**unsigned, "schema": "hive.receipt.v1",
                 "event_id": event["event_id"], "receiver_id": event["receiver_id"]}
    return {**unsigned, "signature": base64.b64encode(key.sign(encode(statement))).decode()}


def _tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS inbox (
        id TEXT PRIMARY KEY, digest TEXT NOT NULL, event TEXT NOT NULL,
        receipt_id TEXT UNIQUE NOT NULL, accepted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("""CREATE TABLE IF NOT EXISTS feedback (
        id TEXT PRIMARY KEY REFERENCES inbox(id), receiver TEXT NOT NULL, ack TEXT NOT NULL,
        project INTEGER NOT NULL, state TEXT NOT NULL, result TEXT)""")
    db.execute("""CREATE INDEX IF NOT EXISTS pending_feedback ON feedback(receiver,state)""")
    db.execute("""CREATE TABLE IF NOT EXISTS claim_intents (
        receiver TEXT PRIMARY KEY, intent TEXT UNIQUE NOT NULL, key_fingerprint TEXT NOT NULL,
        batch_size INTEGER NOT NULL CHECK(batch_size BETWEEN 1 AND 50),
        project INTEGER NOT NULL CHECK(project IN (0,1)),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("""CREATE TABLE IF NOT EXISTS document_index (
        tenant_id TEXT NOT NULL, receiver_id TEXT NOT NULL, entity TEXT NOT NULL, resource_id TEXT NOT NULL,
        version INTEGER NOT NULL, entry TEXT NOT NULL, PRIMARY KEY(tenant_id,receiver_id,entity,resource_id))""")


def accept(db, receiver, message, key, *, project=False):
    with db:
        _tables(db)
        return _persist(db, receiver, message, key, project)


def _persist(db, receiver, message, key, project):
    event = message["event"]
    identity = sha([event["tenant_id"], receiver, event["event_id"]])
    if (event["schema"] != "hive.document.v1" or event["receiver_id"] != receiver
            or identity != message["idempotency_key"] or sha(event) != message["digest"]
            or type(event["source_version"]) is not int or event["source_version"] < 1
            or not re.fullmatch(r"[A-Za-z0-9_.:-]+", event["event_id"])):
        raise ValueError("接收方、事件标识或摘要异常，已停止签收")
    # Integrations applying business effects here must commit those effects
    # with the inbox row. No acknowledgement until durable commit succeeds.
    db.execute("INSERT INTO inbox(id,digest,event,receipt_id) VALUES (?,?,?,?) ON CONFLICT(id) DO NOTHING",
               (identity, message["digest"], encode(event).decode(), uuid.uuid4().hex))
    existing = db.execute("SELECT digest,receipt_id,event FROM inbox WHERE id=?", (identity,)).fetchone()
    if existing[0] != message["digest"] or existing[2] != encode(event).decode():
        raise ValueError("同一事件的内容已变化，已停止签收")
    ack = signed_ack(key, message, existing[1])
    db.execute("""INSERT INTO feedback(id,receiver,ack,project,state) VALUES(?,?,?,?,'ack')
        ON CONFLICT(id) DO UPDATE SET ack=excluded.ack,state='ack',project=max(project,excluded.project)
        WHERE feedback.state IN ('ack','expired','held_ack')""", (identity, receiver, encode(ack).decode(), int(project)))
    return ack


def _claim(client, path, receiver, db, key, project, fingerprint, limit):
    """Retry an interrupted poll under its original lease, even after a process restart.

    Two consumers sharing a local spool can replay the same request concurrently.
    Only the one which still owns this intent can commit the batch. Network waits
    happen outside the write transactions. Empty replies are durable outcomes too.
    """
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""INSERT INTO claim_intents(receiver,intent,key_fingerprint,batch_size,project)
            VALUES (?,?,?,?,?) ON CONFLICT(receiver) DO NOTHING""",
            (receiver, uuid.uuid4().hex, fingerprint, limit, int(project)))
        intent, expected, size, apply = db.execute("""SELECT intent,key_fingerprint,batch_size,project
            FROM claim_intents WHERE receiver=?""", (receiver,)).fetchone()
        if expected != fingerprint:
            raise ValueError("未完成领取与当前接收方公钥不匹配")
    response = client.post(path + "/claim", json={"limit": size},
                           headers={"Idempotency-Key": intent}).raise_for_status()
    batch = response.json()
    if not isinstance(batch, list) or len(batch) > size:
        raise ValueError("领取结果超过批量限制或格式异常")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("DELETE FROM claim_intents WHERE receiver=? AND intent=?", (receiver, intent)).rowcount:
            return 0, False
        seen = set()
        for message in batch:
            identity = message["idempotency_key"]
            if identity in seen:
                raise ValueError("同一领取批次包含重复事件")
            seen.add(identity)
            _persist(db, receiver, message, key, apply)
    return len(batch), not batch and response.headers.get("X-Hive-Claim-Deferred") == "1"


def signed_result(key, event, receipt_id, outcome, observed_version, effect_digest, *,
                  effect="metadata_index", result_id=None):
    body = {"receipt_id": receipt_id, "result_id": result_id or uuid.uuid4().hex,
            "digest": sha(event), "effect": effect, "effect_digest": effect_digest,
            "outcome": outcome, "observed_version": observed_version}
    signed = {**body, "schema": "hive.application.v1", "receiver_id": event["receiver_id"],
              "event_id": event["event_id"]}
    return {**body, "signature": base64.b64encode(key.sign(encode(signed))).decode()}


def _project(db, identity, key):
    # Commit the materialized revision and its signed result together. The
    # external HTTP request happens after this transaction, including on retry.
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT i.event,i.digest,i.receipt_id FROM inbox i JOIN feedback f ON f.id=i.id
            WHERE i.id=? AND f.state='project'""", (identity,)).fetchone()
        if not row:
            return
        event = json.loads(row[0])
        if sha(event) != row[1]:
            raise ValueError("本地收件箱摘要不一致")
        pk = tuple(event[k] for k in ("tenant_id", "receiver_id", "entity", "resource_id"))
        version = event["source_version"]
        entry = {k: event[k] for k in ("tenant_id", "receiver_id", "entity", "resource_id", "source_version",
                                        "event_id", "topic")}
        entry["deleted"] = event["topic"] == event["entity"] + ".deleted"
        db.execute("""INSERT INTO document_index VALUES (?,?,?,?,?,?)
            ON CONFLICT(tenant_id,receiver_id,entity,resource_id) DO UPDATE SET
                version=excluded.version,entry=excluded.entry WHERE excluded.version>document_index.version""",
            (*pk, version, encode(entry).decode()))
        current, stored = db.execute("""SELECT version,entry FROM document_index
            WHERE tenant_id=? AND receiver_id=? AND entity=? AND resource_id=?""", pk).fetchone()
        if current == version and stored != encode(entry).decode():
            raise ValueError("同一业务版本的元数据存在冲突")
        result = signed_result(key, event, row[2], "superseded" if current > version else "applied",
                               current, sha(json.loads(stored)))
        db.execute("UPDATE feedback SET result=?,state='result' WHERE id=?", (encode(result).decode(), identity))


def _queued(db, receiver, stage, *, superseded=None):
    """Page a finite snapshot of work without holding a read cursor across HTTP."""
    end = db.execute("SELECT max(rowid) FROM feedback WHERE receiver=? AND state=?",
                     (receiver, stage)).fetchone()[0] or 0
    after = 0
    while after < end:
        rows = db.execute("""SELECT f.rowid,f.id,f.ack,f.project,f.result,i.event
            FROM feedback f JOIN inbox i ON f.id=i.id
            WHERE f.receiver=? AND f.state=? AND f.rowid>? AND f.rowid<=?
            ORDER BY f.rowid LIMIT 100""", (receiver, stage, after, end)).fetchall()
        if not rows:
            break
        for after, identity, ack, project, result, fact in rows:
            if superseded is None or (json.loads(result)["outcome"] == "superseded") == superseded:
                yield identity, ack, project, result, fact


def _defer(db, response, identity, stage, raw):
    """Only park a specific event on a recognized, event-local refusal.

    A disabled receiver, invalid signature, authentication or network failure
    must still abort the poll, preserving the last durable state.
    """
    if response.status_code not in (404, 409):
        return False
    code = response.json().get("error", {}).get("code")
    if response.status_code == 404 and code == "DELIVERY_MISSING":
        state = "held_" + stage
    elif response.status_code == 409 and code == "STALE_ACK" and stage == "ack":
        state = "expired"
    elif (response.status_code == 409 and code == "NEWER_RESULT_REQUIRED" and stage == "result"
          and json.loads(raw)["outcome"] == "superseded"):
        state = "waiting"
    else:
        return False
    with db:
        db.execute(f"UPDATE feedback SET state=? WHERE id=? AND state=? AND {stage}=?",
                   (state, identity, stage, raw))
    return True


def _drain(client, path, receiver, db, key):
    confirmed = applied = 0
    # No database lock during network I/O. A concurrent replay carries the
    # same proof and only advances precisely the local attempt it observed.
    for identity, raw, project, _, fact in _queued(db, receiver, "ack"):
        ack = json.loads(raw)
        event = json.loads(fact)
        event_id = event["event_id"]
        if sha(event) != ack["digest"] or event["receiver_id"] != receiver:
            raise ValueError("本地签收队列摘要不一致")
        response = client.post(f"{path}/events/{event_id}/ack", json=ack)
        if _defer(db, response, identity, "ack", raw):
            continue
        result = response.raise_for_status().json()
        if (result["state"] != "confirmed" or result["event_id"] != event_id
                or result["receipt_id"] != ack["receipt_id"]):
            raise ValueError("平台确认回执异常")
        with db:
            confirmed += db.execute("UPDATE feedback SET state=? WHERE id=? AND state='ack' AND ack=?",
                                    ("project" if project else "done", identity, raw)).rowcount
    for identity, *_ in _queued(db, receiver, "project"):
        _project(db, identity, key)
    # A superseded version refers to an applied newer proof. Concurrent index
    # updates can commit in a different order than the original inbox inserts.
    for identity, _, _, raw, fact in (entry for later in (False, True)
                                     for entry in _queued(db, receiver, "result", superseded=later)):
        body, event = json.loads(raw), json.loads(fact)
        if event["receiver_id"] != receiver or sha(event) != body["digest"]:
            raise ValueError("本地处理结果与原事件不符")
        response = client.post(f"{path}/events/{event['event_id']}/result", json=body)
        if _defer(db, response, identity, "result", raw):
            continue
        result = response.raise_for_status().json()
        if any(result.get(k) != body[k] for k in ("receipt_id", "result_id", "effect", "outcome", "observed_version")):
            raise ValueError("平台处理结果确认异常")
        with db:
            applied += db.execute("UPDATE feedback SET state='done' WHERE id=? AND state='result' AND result=?",
                                  (identity, raw)).rowcount
    return confirmed, applied


_GAUGES = {"held_ack": "blocked_ack", "held_result": "blocked_result",
           "waiting": "waiting_for_newer", "expired": "waiting_for_lease"}


def run_once(client, receiver, db, key, *, project=False, limit=10, retry_blocked=False):
    path = "/api/platform/v1/integrations/receivers/" + receiver
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("单批事件数应为 1 到 50")
    fingerprint = hashlib.sha256(key.public_key().public_bytes_raw()).hexdigest()
    if client.get(path, params={"limit": 1}).raise_for_status().json()["receiver"]["key_fingerprint"] != fingerprint:
        raise ValueError("公钥与接收方不匹配")
    _tables(db)
    with db:
        db.execute("UPDATE feedback SET state='result' WHERE receiver=? AND state='waiting'", (receiver,))
        if retry_blocked:
            db.execute("""UPDATE feedback SET state=CASE state WHEN 'held_ack' THEN 'ack' ELSE 'result' END
                WHERE receiver=? AND state IN ('held_ack','held_result')""", (receiver,))
    prior, sent = _drain(client, path, receiver, db, key)
    count, deferred = _claim(client, path, receiver, db, key, project, fingerprint, limit)
    confirmed, results = _drain(client, path, receiver, db, key)
    summary = {"claimed": count, "confirmed": confirmed + prior}
    if deferred:
        summary["claim_deferred"] = 1
    if project or sent or results:
        summary["results_confirmed"] = sent + results
    for state, count in db.execute("""SELECT state,count(*) FROM feedback
            WHERE receiver=? AND state IN ('held_ack','held_result','waiting','expired')
            GROUP BY state""", (receiver,)):
        summary[_GAUGES[state]] = count
    return summary


def run_batches(client, receiver, db, key, *, project=False, limit=10, batches=1, retry_blocked=False):
    """Poll until an empty response or the requested number of polls.

    This only reports work completed by this reader. An empty poll does not
    prove there are no queued events, since leases and retry delays exist.
    """
    if type(batches) is not int or batches < 1:
        raise ValueError("轮询批次须为正数")
    totals = {}
    for index in range(batches):
        progress = run_once(client, receiver, db, key, project=project, limit=limit,
                            retry_blocked=retry_blocked and index == 0)
        # A snapshot of outstanding work must not be added across polls.
        for gauge in (*_GAUGES.values(), "claim_deferred"):
            totals.pop(gauge, None)
        for name, amount in progress.items():
            totals[name] = totals.get(name, 0) + amount
        if not progress["claimed"] and not progress.get("claim_deferred"):
            break
    if batches > 1:
        totals.update(polls=index + 1, last_poll_empty=not progress["claimed"])
    return totals


def main():
    parser = argparse.ArgumentParser(description="持久化并签收企业单据通知，支持中断续领")
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--generate", action="store_true", help="生成新密钥并输出公钥，禁止覆盖已有文件")
    parser.add_argument("--base")
    parser.add_argument("--receiver")
    parser.add_argument("--database", type=Path)
    parser.add_argument("--batch-size", type=int, default=10, help="每批请求 1 到 50 条，默认 10 条")
    parser.add_argument("--batches", type=int, default=1, help="本次最多轮询的批次数，领取为空时提前结束")
    parser.add_argument("--apply-index", action="store_true", help="更新本机单据版本索引并另行回传处理凭据")
    parser.add_argument("--retry-blocked", action="store_true", help="按当前权限重新核对曾不可访问的签收和处理凭据")
    args = parser.parse_args()
    if args.generate:
        key = Ed25519PrivateKey.generate()
        with os.fdopen(os.open(args.key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            handle.write(key.private_bytes_raw())
        print(public_key(key))
        return
    if not (args.base and args.database and re.fullmatch("[a-f0-9]{32}", args.receiver or "")):
        parser.error("请指定平台地址、接收方标识和收件箱路径")
    parsed = urlsplit(args.base)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.query
            or parsed.fragment or parsed.path not in {"", "/"} or "\\" in args.base or
            not (parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1"}))):
        parser.error("请使用平台 HTTPS 根地址，仅数字回环地址支持本机 HTTP 验证")
    token = os.environ.get("HIVE_RECEIVER_TOKEN")
    if not token:
        parser.error("请在环境中设置 HIVE_RECEIVER_TOKEN")
    key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    headers = {"Authorization": "Bearer " + token}
    if os.environ.get("HIVE_RECEIVER_ASSIGNMENT"):
        headers["X-Assignment-Id"] = os.environ["HIVE_RECEIVER_ASSIGNMENT"]
    db = sqlite3.connect(args.database, timeout=20)
    try:
        db.execute("PRAGMA synchronous=FULL")
        with httpx.Client(base_url=args.base, headers=headers, trust_env=False, follow_redirects=False, timeout=15) as client:
            summary = run_batches(client, args.receiver, db, key, project=args.apply_index,
                                  limit=args.batch_size, batches=args.batches, retry_blocked=args.retry_blocked)
            print(json.dumps(summary))
            if any(name in summary for name in (*_GAUGES.values(), "claim_deferred")):
                sys.exit(2)
    finally:
        db.close()


if __name__ == "__main__":
    try:
        main()
    except (httpx.HTTPError, ValueError, OSError, sqlite3.Error) as exc:
        status = getattr(getattr(exc, "response", None), "status_code", "")
        sys.exit(f"未确认完成，请核对接收端日志和接收状态（{type(exc).__name__} {status}）")

