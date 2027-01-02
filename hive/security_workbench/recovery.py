"""Fail closed on an uncertain old action; a new generation is not proof."""

from hive.store import ConflictError

from .repository import CHECKS, rows


def require_resumable(service, c, actor, run):
    store = service.store
    checks = rows(store, c, actor, CHECKS, run["project_id"])
    verifications = rows(store, c, actor, "security_verification_results", run["project_id"])
    task_ids = {run["task_id"]}
    for task in rows(store, c, actor, "tasks"):
        if task.get("security_run_id") == run["id"]:
            task_ids.add(task["id"])
    for operation in rows(store, c, actor, "operations"):
        if (
            operation.get("task_id") not in task_ids
            or operation.get("status") not in {"started", "unknown"}
            or operation.get("replay_safe")
        ):
            continue
        arguments = operation.get("arguments")
        if not isinstance(arguments, dict):
            raise ConflictError("原运行存在格式损坏的未决操作，请核对原始回执后恢复。")
        proof = next(
            (
                receipt
                for receipt in checks
                if receipt["run_id"] == run["id"]
                and receipt.get("receipt_key") == "hive:" + operation["operation_key"]
                and receipt.get("asset_id") == arguments.get("asset_id")
                and receipt.get("check_id") == arguments.get("check_id")
            ),
            None,
        )
        if operation["name"] == "security.verification.execute":
            from .verification import VerificationService

            proof = next(
                (
                    receipt
                    for receipt in verifications
                    if receipt.get("run_id") == run["id"]
                    and receipt.get("task_id") == operation["task_id"]
                    and receipt.get("receipt_key") == "hive:" + operation["operation_key"]
                    and receipt.get("asset_id") == arguments.get("asset_id")
                    and receipt.get("check_id") == arguments.get("check_id")
                    and receipt.get("evidence_ids") == [arguments.get("evidence_id")]
                    and receipt.get("scope_digest") == run["scope_digest"]
                    and type(receipt.get("generation")) is int
                    and 1 <= receipt["generation"] <= run["generation"]
                    and receipt.get("origin") == "deterministic_offline_verification"
                    and receipt.get("proof_scope") == "offline_supplied_sample_only"
                    and receipt.get("mode") == "offline"
                    and receipt.get("immutable") is True
                    and receipt.get("network_requests") == 0
                ),
                None,
            )
            if proof is not None:
                evidence = service._resource(
                    c, actor, "security_evidence", arguments["evidence_id"], run["project_id"]
                )
                asset = service._resource(
                    c, actor, "security_assets", arguments["asset_id"], run["project_id"]
                )
                if proof.get("evidence_sha256") != {evidence["id"]: evidence["sha256"]} or proof.get(
                    "source_admission"
                ) != VerificationService(service).source_admission(c, actor, run, asset, evidence):
                    proof = None
        if (
            operation["name"] not in {"security.check.execute", "security.verification.execute"}
            or proof is None
        ):
            raise ConflictError(
                "原运行存在结果未确定的外部操作，恢复不能自动重做；请先核对该操作的实际结果。"
            )
