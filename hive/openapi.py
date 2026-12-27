"""Explicit OpenAPI 3.0/3.1 JSON subset to candidate HTTP tool contracts."""

import copy
import hashlib
import json
import re
from urllib.parse import quote, urlencode, urlsplit

from hive.models import CapabilityCreate

METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}
RESERVED_HEADERS = {
    "authorization",
    "proxy-authorization",
    "host",
    "cookie",
    "connection",
    "content-length",
    "transfer-encoding",
    "idempotency-key",
}


def inline(value, document, seen=(), depth=0, budget=None):
    budget = budget if budget is not None else [0]
    budget[0] += 1
    if budget[0] > 50000:
        raise ValueError("Expanded OpenAPI schemas exceed the import complexity limit")
    if depth > 35:
        raise ValueError("Schema nesting exceeds 35 levels")
    if isinstance(value, list):
        return [inline(item, document, seen, depth + 1, budget) for item in value]
    if not isinstance(value, dict):
        return value
    if "$ref" in value:
        reference = value["$ref"]
        if not isinstance(reference, str) or not reference.startswith("#/"):
            raise ValueError("Only local OpenAPI references are supported")
        if reference in seen:
            raise ValueError("Recursive references require a manually defined tool contract")
        target = document
        for segment in reference[2:].split("/"):
            target = target[segment.replace("~1", "/").replace("~0", "~")]
        return inline(
            {**target, **{key: item for key, item in value.items() if key != "$ref"}},
            document,
            (*seen, reference),
            depth + 1,
            budget,
        )
    output = {
        key: inline(item, document, seen, depth + 1, budget)
        for key, item in value.items()
        if key != "nullable"
    }
    if value.get("nullable") and "type" in output:
        types = output["type"] if isinstance(output["type"], list) else [output["type"]]
        output["type"] = list(dict.fromkeys([*types, "null"]))
    return output


def base_url(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or "{" in value
    ):
        raise ValueError(
            "Provide an absolute HTTP(S) base URL without credentials, query, fragment or variables"
        )
    return value.rstrip("/")


def preview(document, prefix, override=None, credential_id=None, scope="private"):
    if len(json.dumps(document).encode()) > 2_000_000 or not re.fullmatch(r"[a-z][a-z0-9_.-]{1,30}", prefix):
        raise ValueError(
            "OpenAPI JSON must be at most 2 MB and prefix must be 2..31 lowercase letters/digits/dots/dashes"
        )
    if not str(document.get("openapi", "")).startswith(("3.0.", "3.1.")):
        raise ValueError("Supported OpenAPI document versions: 3.0 and 3.1 (JSON)")
    if not isinstance(document.get("paths"), dict):
        raise ValueError("OpenAPI document requires a paths object")  # noqa: TRY004 - API contract error
    candidates, warnings, names = [], [], set()
    budget = [0]
    for path, path_item in document.get("paths", {}).items():
        if not isinstance(path_item, dict):
            continue
        for method, operation in path_item.items():
            if method not in METHODS:
                continue
            identity = f"{method.upper()} {path}"
            try:
                if len(candidates) >= 300:
                    raise ValueError("Import at most 300 operations per document")
                operation = inline(operation, document, budget=budget)
                servers = (
                    operation.get("servers") or path_item.get("servers") or document.get("servers") or []
                )
                server = base_url(override or (servers[0].get("url") if servers else ""))
                if (
                    not path.startswith("/")
                    or path.startswith("//")
                    or any(part in {".", ".."} for part in path.split("/"))
                    or "?" in path
                    or "#" in path
                ):
                    raise ValueError("Operation path must be absolute within the configured service")
                identifier = operation.get("operationId") or f"{method}_{path}"
                identifier = re.sub(r"[^a-z0-9_.-]+", "_", identifier.lower()).strip("_.-")[:40]
                name = f"{prefix}.{identifier or method}"
                if name in names:
                    name += "_" + hashlib.sha256(identity.encode()).hexdigest()[:6]
                fields, required, mapping = {}, [], {"path": [], "query": [], "headers": []}
                parameters = {}
                for parameter in [*path_item.get("parameters", []), *operation.get("parameters", [])]:
                    parameter = inline(parameter, document, budget=budget)
                    parameters[(parameter.get("in"), parameter.get("name"))] = parameter
                for (location, key), parameter in parameters.items():
                    if location not in {"path", "query", "header"}:
                        raise ValueError(f"Unsupported parameter location: {location}")
                    if not isinstance(key, str) or not key:
                        raise ValueError("Parameter requires a name")
                    if location == "header" and key.lower() in RESERVED_HEADERS:
                        raise ValueError(f"Header {key} must be supplied through service credentials")
                    schema = parameter.get("schema", {})
                    if schema.get("type") not in {"string", "integer", "number", "boolean"}:
                        raise ValueError(
                            f"Parameter {key} requires a scalar schema; object/array serialization is not supported"
                        )
                    if parameter.get("style", "form" if location == "query" else "simple") != (
                        "form" if location == "query" else "simple"
                    ):
                        raise ValueError(f"Unsupported parameter style for {key}")
                    group = "headers" if location == "header" else location
                    section = fields.setdefault(
                        group,
                        {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
                    )
                    section["properties"][key] = schema
                    mapping[group].append(key)
                    if parameter.get("required") or location == "path":
                        section["required"].append(key)
                        if group not in required:
                            required.append(group)
                declared = set(mapping["path"])
                if set(re.findall(r"\{([^{}]+)\}", path)) != declared:
                    raise ValueError("Path placeholders must exactly match declared path parameters")
                if operation.get("requestBody"):
                    body = operation["requestBody"]
                    if "application/json" not in body.get("content", {}):
                        raise ValueError("Only application/json request bodies are supported")
                    fields["body"] = body["content"]["application/json"].get("schema", {})
                    if body.get("required"):
                        required.append("body")
                response = next(
                    (
                        value
                        for status, value in operation.get("responses", {}).items()
                        if str(status).startswith("2") and value.get("content", {}).get("application/json")
                    ),
                    None,
                )
                configuration = {
                    "url": server + path,
                    "method": method.upper(),
                    "request_mapping": mapping,
                    "parse_json": response is not None,
                }
                if credential_id:
                    configuration["credential_id"] = credential_id
                properties = {
                    "status": {"type": "integer"},
                    "url": {"type": "string"},
                    "content": {"type": "string"},
                }
                if response:
                    properties["data"] = response["content"]["application/json"].get("schema", {})
                candidate = CapabilityCreate(
                    name=name,
                    description=f"{operation.get('summary') or identity}\n{operation.get('description', '')}"[
                        :4000
                    ],
                    kind="http",
                    input_schema={
                        "type": "object",
                        "properties": fields,
                        "required": required,
                        "additionalProperties": False,
                    },
                    output_schema={
                        "type": "object",
                        "properties": properties,
                        "required": ["status", "url", "content", *(["data"] if response else [])],
                    },
                    configuration=configuration,
                    scope=scope,
                ).model_dump()
                candidates.append({"operation": identity, "candidate": candidate})
                names.add(name)
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                warnings.append({"operation": identity, "reason": str(error)[:600]})
    return {
        "operations": candidates,
        "warnings": warnings,
        "title": document.get("info", {}).get("title", "OpenAPI"),
    }


def bind_request(configuration, arguments):
    mapping = configuration.get("request_mapping")
    if mapping is None:
        return configuration["url"], arguments, {}
    if not isinstance(mapping, dict):
        raise TypeError("request_mapping must be an object")
    url = configuration["url"]
    for key in mapping.get("path", []):
        value = str(arguments.get("path", {}).get(key, ""))
        if not value or value in {".", ".."}:
            raise ValueError(f"Path parameter {key} is missing or invalid")
        url = url.replace("{" + key + "}", quote(value, safe=""))
    if re.search(r"\{[^{}]+\}", url):
        raise ValueError("Unresolved path parameter")
    query = {
        key: arguments.get("query", {})[key]
        for key in mapping.get("query", [])
        if key in arguments.get("query", {})
    }
    query = {key: str(value).lower() if isinstance(value, bool) else value for key, value in query.items()}
    if query:
        url += ("&" if "?" in url else "?") + urlencode(query)
    headers = {}
    for key in mapping.get("headers", []):
        if key.lower() in RESERVED_HEADERS or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9a-zA-Z-]+", key):
            raise ValueError("Reserved or invalid request header")
        if key in arguments.get("headers", {}):
            value = str(arguments["headers"][key])
            if "\r" in value or "\n" in value:
                raise ValueError("Header values cannot contain newlines")
            headers[key] = value
    return url, arguments.get("body"), headers


def export_candidate(item):
    result = {
        key: copy.deepcopy(item[key])
        for key in (
            "name",
            "description",
            "input_schema",
            "output_schema",
            "configuration",
            "test_cases",
            "scope",
        )
        if key in item
    }
    result["kind"] = item.get("executor_kind", item.get("kind", "http"))
    # Auth is portable only by deliberately configuring a credential in the destination.
    for key in ("credential_id", "headers", "env", "api_key", "token", "password"):
        result["configuration"].pop(key, None)
    return result
