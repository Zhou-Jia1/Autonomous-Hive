"""Bind an independently committed partner record to a specific accepted event.

The adapter can be used inside the partner's SQLite transaction, or with an
existing, exported receipt and its original supporting file. It never contacts
a server and never updates Hive business records. The usual receiver sends the
signed result from its durable queue on the next poll.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from contextlib import closing

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

if __package__:
    from .receive_business_events import encode, sha, signed_result
else:
    from receive_business_events import encode, sha, signed_result

IDENTITY = ("tenant_id", "receiver_id", "event_id", "resource_id", "entity", "source_version")
FIELDS = {*IDENTITY, "schema", "receipt_id", "outcome", "reference", "recorded_at", "evidence_sha256"}


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _object(values):
    item = dict(values)
    _check(len(item) == len(values), "处理单含有重复字段")
    return item


def read_record(path):
    with path.open("rb") as file:
        raw = file.read(65537)
    _check(len(raw) <= 65536, "处理单超过 64 KiB，仅需引用业务资料的摘要")
    value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object)
    validate(value)
    return value


def file_digest(path):
    with path.open("rb") as file:
        first = file.read(65536)
        _check(bool(first), "不能以空文件作为外部处理依据")
        digest = hashlib.sha256(first)
        for block in iter(lambda: file.read(262144), b""):
            digest.update(block)
    return digest.hexdigest()


def validate(record):
    _check(isinstance(record, dict) and set(record) == FIELDS and record["schema"] == "hive.partner.v1",
           "外部处理单字段或版本不符")
    _check(all(isinstance(record[k], str) and 0 < len(record[k]) <= 200 and record[k].isprintable()
               and record[k] == record[k].strip() for k in FIELDS - {"source_version"}),
           "处理单标识、日期或摘要格式不符")
    _check(type(record["source_version"]) is int and 1 <= record["source_version"] <= 2147483647,
           "单据版本无效")
    _check(record["outcome"] in {"applied", "rejected"} and re.fullmatch("[a-f0-9]{64}", record["evidence_sha256"]),
           "请提供明确的外部处理结果和原始依据 SHA-256")
    _check(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})",
                        record["recorded_at"]) and datetime.fromisoformat(record["recorded_at"]).tzinfo,
           "接收方记录时间需带时区")


def match_record(record, event, receipt_id):
    validate(record)
    _check(all(record[k] == event[k] for k in IDENTITY) and receipt_id == record["receipt_id"],
           "外部记录与单据、签收凭证或业务版本不一致")


def queue_in_transaction(db, key, record):
    """Stage a signed result without committing remote business work on the caller's behalf.

    The caller must start a local transaction and commit the partner change
    and this queue entry together. Any failure must roll that transaction back.
    """
    if not db.in_transaction:
        raise RuntimeError("请在本地业务写入所用的同一个显式事务中登记结果")
    validate(record)
    receiver = record["receiver_id"]
    identity = sha([record["tenant_id"], receiver, record["event_id"]])
    row = db.execute("""SELECT i.event,i.receipt_id,i.digest,f.state,f.project,f.ack,f.result
        FROM inbox i JOIN feedback f ON f.id=i.id WHERE i.id=? AND f.receiver=?""",
        (identity, receiver)).fetchone()
    _check(row is not None and row[3] in {"done", "result", "held_result"}, "需先完成本条事件的持久化签收和平台确认")
    _check(not row[4], "该事件已有索引处理方式，请勿改写为业务处理")
    event = json.loads(row[0])
    match_record(record, event, row[1])
    ack = json.loads(row[5])
    _check(sha(event) == row[2] == ack["digest"] and event["schema"] == "hive.document.v1"
           and ack["outcome"] == "accepted" and ack["receipt_id"] == row[1], "原事件或签收信息不一致")
    signed = {k: ack[k] for k in ("challenge", "digest", "outcome", "receipt_id")}
    signed.update(schema="hive.receipt.v1", event_id=event["event_id"], receiver_id=receiver)
    signature = base64.b64decode(ack["signature"], validate=True)
    key.public_key().verify(signature, encode(signed))
    digest = sha(record)
    ref = sha([receiver, record["reference"]])
    # Store no customer name, partner document number or original evidence here.
    db.execute("""CREATE TABLE IF NOT EXISTS partner_effects (
        id TEXT PRIMARY KEY REFERENCES inbox(id), ref TEXT UNIQUE NOT NULL,
        effect_digest TEXT NOT NULL, result_id TEXT NOT NULL UNIQUE)""")
    prior = db.execute("SELECT ref,effect_digest,result_id FROM partner_effects WHERE id=?", (identity,)).fetchone()
    if prior is not None:
        _check(prior[:2] == (ref, digest) and row[6], "本次签收已有不同的业务处理结果")
        body = json.loads(row[6])
        expected = signed_result(key, event, row[1], record["outcome"], event["source_version"], digest,
                                 effect="partner_record", result_id=prior[2])
        _check(body == expected, "本地已保存的处理凭据与原始依据不一致")
        return {"result_id":prior[2], "queued":False, "confirmed":row[3] == "done"}
    _check(row[3] == "done" and row[6] is None, "已有其他处理结果，未覆盖")
    _check(not db.execute("SELECT 1 FROM partner_effects WHERE ref=?", (ref,)).fetchone(),
           "外部处理编号已用于其他签收")
    body = signed_result(key, event, row[1], record["outcome"], event["source_version"], digest,
                         effect="partner_record")
    db.execute("INSERT INTO partner_effects(id,ref,effect_digest,result_id) VALUES (?,?,?,?)",
               (identity, ref, digest, body["result_id"]))
    updated = db.execute("""UPDATE feedback SET state='result',result=? WHERE id=? AND state='done'
        AND project=0 AND result IS NULL""", (encode(body).decode(), identity))
    _check(updated.rowcount == 1, "签收记录已经变更，未重复登记")
    return {"result_id":body["result_id"], "queued":True, "confirmed":False}


def main():
    parser = argparse.ArgumentParser(description="离线登记合作方已完成的业务处理，等待接收端另行回传")
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--record", type=Path, required=True, help="合作方导出的 hive.partner.v1 处理单")
    parser.add_argument("--material", type=Path, required=True, help="与处理单摘要匹配的原始凭据文件")
    args = parser.parse_args()
    record = read_record(args.record)
    _check(file_digest(args.material) == record["evidence_sha256"], "原始业务依据摘要不符")
    key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    database = args.database.resolve(strict=True).as_uri() + "?mode=rw"
    with closing(sqlite3.connect(database, uri=True, timeout=15)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        with db:
            db.execute("BEGIN IMMEDIATE")
            status = queue_in_transaction(db, key, record)
    print(json.dumps(status))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError, sqlite3.Error, InvalidSignature) as err:
        sys.exit("未登记处理结果，请核对业务资料、接收方和签收状态。" + type(err).__name__)

