"""Verify a downloaded receipt against an independently pinned receiver key offline."""
import argparse
from base64 import b64decode, b64encode
import hashlib
import json
from pathlib import Path
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def _check(condition, text):
    if not condition:
        raise ValueError(text)


def _decode(text, size):
    raw = b64decode(text, validate=True)
    _check(len(raw) == size and b64encode(raw).decode() == text, "无效的 Base64 长度或编码")
    return raw


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True).encode()


def _sha(value):
    return hashlib.sha256(_encode(value)).hexdigest()


def _unique(pairs):
    fields = dict(pairs)
    _check(len(fields) == len(pairs), "凭据文件含有重复字段")
    return fields


def _verify_one(bundle, fingerprint, event_id):
    """No server imports, no clock trust and no network lookup of the public key."""
    _check(bundle["algorithm"] == "Ed25519", "不支持的签名算法")
    raw = _decode(bundle["public_key"], 32)
    _check(hashlib.sha256(raw).hexdigest() == fingerprint.strip().lower(), "与预先登记的公钥指纹不一致")
    public = Ed25519PublicKey.from_public_bytes(raw)
    event = bundle["event"]
    _check(set(event) == {"schema", "entity", "tenant_id", "company_id", "dept_id", "receiver_id", "event_id",
                          "topic", "resource_id", "source_version", "created_at"}
           and event["schema"] == "hive.document.v1" and type(event["source_version"]) is int
           and event["source_version"] >= 1, "事件契约不符")
    _check(event_id is None or event_id == event["event_id"], "事件编号不一致")

    def signed(source, schema):
        item = bundle[source]
        encoded = item["statement"].encode()
        public.verify(_decode(item["signature"], 64), encoded)
        body = json.loads(encoded, object_pairs_hook=_unique)
        _check(encoded == _encode(body), "签名载荷非规范 JSON")
        _check(body["schema"] == schema and body["digest"] == _sha(event)
               and all(body[k] == event[k] for k in ("event_id", "receiver_id")), "凭据与原事件不符")
        return body

    receipt = signed("acceptance", "hive.receipt.v1")
    fields = {"schema", "event_id", "receiver_id", "receipt_id", "digest", "outcome"}
    _check(set(receipt) == fields | {"challenge"} and re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", receipt["receipt_id"])
           and receipt["outcome"] == "accepted" and re.fullmatch("[0-9a-f]{64}", receipt["challenge"]),
           "该凭据不是有效的签收确认")
    result = {"event_id": event["event_id"], "receiver_id": event["receiver_id"],
              "receipt_id": receipt["receipt_id"], "source_version": event["source_version"],
              "accepted": True, "application": None}
    if bundle.get("application") is not None:
        proof = signed("application", "hive.application.v1")
        outcome, observed = proof["outcome"], proof["observed_version"]
        _check(set(proof) == fields | {"result_id", "effect", "effect_digest", "observed_version"}
               and re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", proof["result_id"])
               and proof["receipt_id"] == receipt["receipt_id"] and outcome in {"applied", "rejected", "superseded"}
               and proof["effect"] in {"metadata_index", "partner_record"}
               and re.fullmatch("[0-9a-f]{64}", proof["effect_digest"])
               and type(observed) is int and observed <= 2147483647
               and (observed > event["source_version"] if outcome == "superseded"
                                              else observed == event["source_version"]), "处理结果与签收凭据不符")
        if proof["effect"] == "metadata_index" and outcome == "applied":
            entry = {k: event[k] for k in ("tenant_id", "receiver_id", "entity", "resource_id", "source_version",
                                           "event_id", "topic")}
            entry["deleted"] = event["topic"] == event["entity"] + ".deleted"
            _check(proof["effect_digest"] == _sha(entry), "索引摘要不符")
        result["application"] = {k: proof[k] for k in ("effect", "outcome", "observed_version", "result_id",
                                                         "effect_digest")}
    return result


def verify(bundle, fingerprint, *, event_id=None):
    """A superseded result alone does not prove that the newer action was applied."""
    result = _verify_one(bundle, fingerprint, event_id)
    proof = result["application"]
    if not proof or proof["outcome"] != "superseded":
        _check("superseded_by" not in bundle, "普通凭据不应包含替代版本")
        return result
    newer = bundle.get("superseded_by")
    _check(isinstance(newer, dict) and "superseded_by" not in newer, "缺少独立的较新版本凭据，请重新导出")
    verified = _verify_one(newer, fingerprint, None)
    observed = verified["application"]
    _check(all(bundle["event"][k] == newer["event"][k] for k in (
        "tenant_id", "company_id", "dept_id", "receiver_id", "entity", "resource_id"))
        and result["event_id"] != verified["event_id"] and result["receipt_id"] != verified["receipt_id"]
        and verified["source_version"] == proof["observed_version"]
        and observed and observed["outcome"] == "applied" and observed["effect"] == proof["effect"]
        and observed["result_id"] != proof["result_id"] and observed["effect_digest"] == proof["effect_digest"],
        "较新版本的单据、签收或处理依据不一致")
    result["superseded_by"] = verified
    return result


def verify_partner(bundle, fingerprint, record_path, material_path, *, event_id=None):
    """Match two offline files to the receiver's signature, not a claimed network action."""
    if __package__:
        from .partner_record import read_record, file_digest, match_record
    else:
        from partner_record import read_record, file_digest, match_record
    verified = verify(bundle, fingerprint, event_id=event_id)
    effective = verified.get("superseded_by", verified)
    proof = effective["application"]
    _check(proof and proof["effect"] == "partner_record", "缺少外部业务处理凭据")
    record = read_record(record_path)
    match_record(record, bundle.get("superseded_by", bundle)["event"], effective["receipt_id"])
    _check(_sha(record) == proof["effect_digest"] and record["outcome"] == proof["outcome"]
           and file_digest(material_path) == record["evidence_sha256"], "原始文件或外部处理单与签名不符")
    return {**verified, "material_matched": True, "material_event_id": effective["event_id"]}


def main():
    args = argparse.ArgumentParser(description="离线核实接收方签名与事件摘要。日期为平台记录时间，不作为外部时间证明。")
    args.add_argument("evidence", type=Path)
    args.add_argument("--fingerprint", required=True, help="请使用独立留存的登记公钥 SHA-256 指纹")
    args.add_argument("--event", help="预期的事件编号")
    args.add_argument("--partner-record", type=Path, help="可选，独立留存的外部处理单")
    args.add_argument("--material", type=Path, help="与外部处理单一同核对的原始依据")
    parsed = args.parse_args()
    if bool(parsed.partner_record) != bool(parsed.material):
        args.error("请同时提供外部处理单和原始依据")
    try:
        with parsed.evidence.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        _check(len(raw) <= 1024 * 1024, "凭据文件超出格式范围")
        bundle = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
        if parsed.partner_record:
            result = verify_partner(bundle, parsed.fingerprint, parsed.partner_record, parsed.material,
                                    event_id=parsed.event)
        else:
            result = verify(bundle, parsed.fingerprint, event_id=parsed.event)
    except (OSError, KeyError, TypeError, AttributeError, ValueError, RecursionError, InvalidSignature) as exc:
        args.error("验签未通过，请核对原文件和独立登记的公钥指纹。" + type(exc).__name__)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()

