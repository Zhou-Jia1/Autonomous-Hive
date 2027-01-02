"""Discoverable check contracts; external scanners remain unavailable until implemented."""

from __future__ import annotations

from .checks import check_definitions

DEFINITIONS = [
    {
        "name": "security.check.execute",
        "title": "执行受控安全检查",
        "category": "security",
        "read_only": False,
        "description": "Execute one fixed deterministic check for an asset selected in the current security run. "
        "The server rechecks current authority, scope and generation on each operation. "
        "Returns a dehydrated receipt; raw traffic is archived privately. No arbitrary commands or URLs.",
        "input_schema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string", "minLength": 1, "maxLength": 200},
                "check_id": {"type": "string", "enum": [item["check_id"] for item in check_definitions()]},
            },
            "required": ["asset_id", "check_id"],
            "additionalProperties": False,
        },
    }
]


def capabilities(*, lab=None):
    adapters = [
        {
            "id": name,
            "available": False,
            "configured": False,
            "reason": "No controlled adapter is installed/configured; host commands are not forwarded.",
            "contract": {
                "input": "current run, project-bound asset, fixed check_id",
                "effect": effect,
                "requires": ["current authority", "scope intersection", "generation fence"],
                "output": "structured receipt plus immutable evidence",
                "arbitrary_commands": False,
            },
        }
        for name, effect in (
            ("nuclei", "read_only_template"),
            ("recon", "read_only_discovery"),
            ("oob", "controlled_callback"),
        )
    ]
    adapters.append(
        {
            "id": "isolated_http_lab",
            **(
                lab.health()
                if lab is not None
                else {"available": False, "reason": "Docker fixture health has not been checked."}
            ),
        }
    )
    checks = [
        {
            **item,
            "id": item["check_id"],
            "type": item["effect"],
            "available": item["check_id"] != "lab.http_fixture" or adapters[-1]["available"],
        }
        for item in check_definitions()
    ]
    return {
        "checks": checks,
        "adapters": adapters,
        "model_required": False,
        "raw_evidence_in_model_context": False,
    }
