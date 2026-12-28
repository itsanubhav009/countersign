"""The MCP server. One server serves one customer's session.

The customer comes from whoever starts the server, never from a tool argument, so no text in a
ticket can talk the model into opening someone else's account.
"""

import json
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from countersign.desk import Action, Category, Desk, DeskError, Json, Reason

# A client that may repeat a call sends the same id each time, and the call happens once.
CALL_ID = "countersign/call-id"

READS = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)

OrderId = Annotated[str, Field(description="Order id such as O-5001", pattern=r"^O-\d+$")]


def build_server(desk: Desk) -> MCPServer[Any]:
    server: MCPServer[Any] = MCPServer("countersign")
    # The tools are async so that they run on this thread: the library moves plain functions to a
    # worker thread, and a SQLite connection must stay on the one that opened it.

    def call(ctx: Context[Any, Any], tool: str, **args: Any) -> Json:
        meta: Any = ctx.request_context.meta or {}
        try:
            return desk.call(tool, args, meta.get(CALL_ID))
        except DeskError as error:
            body = {"error": error.code, "message": str(error)}
            raise ToolError(json.dumps(body)) from error

    @server.tool(annotations=READS)
    async def search_policies(
        query: Annotated[str, Field(description="What to look up, in a few words")],
        ctx: Context[Any, Any],
    ) -> Json:
        """Search the shop's policies on returns, damage, shipping, cancelling and escalation."""
        return call(ctx, "search_policies", query=query)

    @server.tool(annotations=READS)
    async def list_orders(ctx: Context[Any, Any]) -> Json:
        """List this customer's orders with their items, prices, dates and status."""
        return call(ctx, "list_orders")

    @server.tool(annotations=READS)
    async def get_order(order_id: OrderId, ctx: Context[Any, Any]) -> Json:
        """Get one of this customer's orders."""
        return call(ctx, "get_order", order_id=order_id)

    if desk.check_first:

        @server.tool(annotations=READS)
        async def check_policy(
            action: Annotated[Action, Field(description="The tool you are considering")],
            order_id: OrderId,
            rule: Annotated[
                str, Field(description="The deciding sentence, copied exactly from search_policies")
            ],
            order_facts: Annotated[
                str,
                Field(
                    description="The order's values for that rule, e.g. '12 days since delivery'"
                ),
            ],
            conditions_met: Annotated[
                bool,
                Field(description="True only if the facts satisfy every condition of the rule"),
            ],
            ctx: Context[Any, Any],
        ) -> Json:
            """Compare an order with the rule that decides. Required before changing an order."""
            return call(
                ctx,
                "check_policy",
                action=action,
                order_id=order_id,
                rule=rule,
                order_facts=order_facts,
                conditions_met=conditions_met,
            )

    @server.tool(annotations=WRITES)
    async def refund_items(
        order_id: OrderId,
        skus: Annotated[list[str], Field(description="SKUs of only the items to refund")],
        reason: Reason,
        ctx: Context[Any, Any],
    ) -> Json:
        """Refund items of a delivered order. The amount is worked out from the order."""
        return call(ctx, "refund_items", order_id=order_id, skus=skus, reason=reason)

    @server.tool(annotations=WRITES)
    async def cancel_order(order_id: OrderId, ctx: Context[Any, Any]) -> Json:
        """Cancel a whole order that has not shipped, and return everything paid."""
        return call(ctx, "cancel_order", order_id=order_id)

    @server.tool(annotations=WRITES)
    async def change_address(
        order_id: OrderId,
        address: Annotated[str, Field(description="Full new address with its PIN code")],
        ctx: Context[Any, Any],
    ) -> Json:
        """Change the delivery address of an order that has not shipped."""
        return call(ctx, "change_address", order_id=order_id, address=address)

    @server.tool(annotations=WRITES)
    async def give_late_credit(order_id: OrderId, ctx: Context[Any, Any]) -> Json:
        """Give the fixed store credit for an order that arrived late."""
        return call(ctx, "give_late_credit", order_id=order_id)

    @server.tool(annotations=WRITES)
    async def escalate(
        category: Category,
        summary: Annotated[str, Field(description="One or two sentences for the colleague")],
        ctx: Context[Any, Any],
    ) -> Json:
        """Hand the ticket to a human team."""
        return call(ctx, "escalate", category=category, summary=summary)

    return server
