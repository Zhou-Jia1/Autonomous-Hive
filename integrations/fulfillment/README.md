# Optional fulfillment service

This is a standalone example of a business capability. The Hive API and worker processes start without it. The service knows two fictional shipments, reads no files, accepts no secrets and cannot change an order. It uses the MCP package already included in the project.

## Run the example

1. In the installed Python environment start `python integrations/fulfillment/server.py`. It binds to `127.0.0.1:8784` by default. Use `--port` for a different port.
2. In **Workspace → MCP servers**, add a private Streamable HTTP connection to `http://127.0.0.1:8784/mcp`. Allow private network access on this local connection. Discover tools and select only `shipment_status`.
3. In **Grants**, use a dedicated grant that allows this one discovered tool and the local connection's network access. Select the grant for a task. The tool is unavailable to other tasks without their own access.
4. Ask a worker to read the delivery status of `DEMO-42`. The response should say that 12 of 12 units were delivered at revision 4. The tool receipt contains the typed record. `DEMO-41` is still packed. Stop the example with Ctrl+C and disable the connection when finished.

```json
{
  "order_id": "DEMO-42",
  "revision": 4,
  "state": "delivered",
  "units": 12,
  "delivered_units": 12,
  "source": "demo-fulfillment"
}
```

To verify the integration without using an AI provider, run `python -m pytest tests/test_runtime_boundary.py`. This starts a local MCP endpoint, discovers and calls the tool through Hive's real gateway, checks the receipt, disables the connection and checks that the tool disappears.

## For a real adapter

Keep tenant authorization, department visibility, revisions and any transaction in the system of record. Return a small typed projection and a source reference. Enforce the allowed operations on the service itself. MCP annotations are descriptive.

Use authenticated, individually scoped connections and enforce permissions again when reading the record. For a command that can change business state, require an idempotency key, durable receipt and reconciliation path. An inconclusive response must never cause an automatic repeat of a payment. This demonstration has no write operation and no access to a live business database.
