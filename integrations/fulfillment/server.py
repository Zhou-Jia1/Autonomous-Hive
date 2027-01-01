"""Optional read-only MCP example. Run separately, bind only to IPv4 loopback."""

from __future__ import annotations

import argparse
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict


class Shipment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    order_id: Literal["DEMO-41", "DEMO-42"]
    revision: int
    state: Literal["packed", "delivered"]
    units: int
    delivered_units: int
    source: Literal["demo-fulfillment"] = "demo-fulfillment"


SAMPLES = {
    "DEMO-41": Shipment(order_id="DEMO-41", revision=2, state="packed", units=8, delivered_units=0),
    "DEMO-42": Shipment(order_id="DEMO-42", revision=4, state="delivered", units=12, delivered_units=12),
}


def build(port: int = 8784):
    server = FastMCP(
        "Sample fulfillment", host="127.0.0.1", port=port, json_response=True, stateless_http=True
    )

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        )
    )
    def shipment_status(order_id: Literal["DEMO-41", "DEMO-42"]) -> Shipment:
        """Return one fictional order status. No payment, invoice or order mutation is available."""
        return SAMPLES[order_id]

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8784)
    build(parser.parse_args().port).run(transport="streamable-http")
