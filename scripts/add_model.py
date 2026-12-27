"""Connect a model from the terminal: the same checks as Setup -> Model, without a browser.

The API key is read with hidden input (or from HIVE_MODEL_API_KEY), sealed with this data
directory's vault, and never printed. The model must pass the structured-output connection
test before it is saved, exactly like the console's "Test connection".

    uv run python scripts/add_model.py --data-dir .hive-console \
        --base-url https://api.deepseek.com/v1 --model deepseek-chat

Run it from the backend directory while the server is up or down; the store handles both.
"""

import argparse
import asyncio
import getpass
import os
import sys
import time
from pathlib import Path

from hive.auth import SecretVault
from hive.models import ProviderCreate
from hive.postgres import open_store
from hive.provider import ModelProvider, ProviderError, api_bases

TEST_SYSTEM = (
    'Return only this JSON: {"action":"complete","summary":"Connection test passed",'
    '"output":{"ok":true}}. This is a connection check. Do not call tools.'
)


def account(store, email):
    with store._connect() as connection:
        rows = connection.execute("SELECT id, email FROM users ORDER BY created_at").fetchall()
    if not rows:
        sys.exit("No account exists in this data directory yet. Create one in the console first.")
    if email:
        rows = [row for row in rows if row["email"] == email.strip().casefold()]
        if not rows:
            sys.exit(f"No account with email {email} in this data directory.")
    elif len(rows) > 1:
        sys.exit("Several accounts exist; choose one with --email.")
    return store.principal(rows[0]["id"])


async def probe(configuration, key):
    test = {**configuration, "timeout_seconds": min(configuration["timeout_seconds"], 60), "max_output_tokens": 1024}
    started = time.perf_counter()
    result = await ModelProvider().decide(test, key, TEST_SYSTEM, {"test": "hive_connection", "instruction": "Return the requested JSON object."})
    if result.decision.action != "complete" or result.decision.output.get("ok") is not True:
        raise ProviderError("The model answered but did not return the requested JSON", code="decision_format")
    return round((time.perf_counter() - started) * 1000), result.tokens, result.resolved_base_url


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", default=os.environ.get("HIVE_DATA_DIR", ".hive"))
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--name", default=None)
    parser.add_argument("--email", default=None, help="Account to add the model to (default: the only account)")
    parser.add_argument("--output-token-parameter", choices=["max_tokens", "max_completion_tokens"], default="max_tokens")
    parser.add_argument("--max-output-tokens", type=int, default=4096)
    parser.add_argument("--priority", type=int, default=5, help="Higher wins when several models are enabled (default 5)")
    args = parser.parse_args()

    directory = Path(args.data_dir).resolve()
    if not (directory / "hive.db").exists():
        sys.exit(f"No hive database in {directory}. Check --data-dir.")
    store = open_store(directory)
    principal = account(store, args.email)

    key = os.environ.get("HIVE_MODEL_API_KEY") or getpass.getpass("API key (hidden): ")
    configuration = ProviderCreate.model_validate(
        {
            "name": args.name or args.model,
            "base_url": args.base_url.strip(),
            "model": args.model.strip(),
            "api_key": key,
            "max_output_tokens": args.max_output_tokens,
            "priority": args.priority,
            "output_token_parameter": args.output_token_parameter,
        }
    ).model_dump()
    api_bases(configuration["base_url"])

    print(f"Testing {configuration['model']} at {configuration['base_url']} …")
    try:
        latency, tokens, resolved = asyncio.run(probe(configuration, key))
    except ProviderError as error:
        status = f" (HTTP {error.status_code})" if getattr(error, "status_code", None) else ""
        sys.exit(f"Connection test failed{status}: {str(error)[:300]}. Nothing was saved.")
    print(f"Passed: {latency} ms, {tokens} tokens, endpoint {resolved}")

    data = {**configuration, "api_key": SecretVault(directory).seal(key)}
    saved = store.create("providers", data, principal)
    print(f"Saved “{saved['name']}” for {principal.email} (priority {saved['priority']}). The key is sealed; it is not shown again.")


if __name__ == "__main__":
    main()
