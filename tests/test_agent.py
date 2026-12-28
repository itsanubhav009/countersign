import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import Script, call
from mcp import Client, StdioServerParameters

from countersign import approvals
from countersign.agent import Agent, Run, load, save, start
from countersign.desk import Desk, Fault
from countersign.llm import ChatModel, ModelError
from countersign.server import build_server

REFUND_TOASTER = call("refund_items", order_id="O-5102", skus=["TST-5"], reason="damaged")
REFUND_BREAD_BIN = call("refund_items", order_id="O-5103", skus=["BRD-2"], reason="damaged")


async def advance(model: Any, desk: Desk, run: Run | None = None) -> Run:
    run = run or start(desk.customer_id, "test", "prompt", "ticket")
    async with Client(build_server(desk)) as client:
        return await Agent(model, client, desk.db, max_model_calls=4, first_wait=0.001).advance(run)


def refunds(db: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in db.execute("SELECT order_id, sku, amount FROM refunds")]


async def test_answers_after_reading_the_tool_result(desk: Desk) -> None:
    model = Script([call("get_order", order_id="O-5101")], "It arrived on 6 March.")
    run = await advance(model, desk)
    assert (run.status, run.reply) == ("done", "It arrived on 6 March.")
    result = json.loads(model.seen[1][-1]["content"])
    assert result["items"][0]["price"] == 2499
    assert (run.input_tokens, run.output_tokens, run.model_calls) == (20, 10, 2)


async def test_stops_for_a_person_then_continues_from_storage(desk: Desk) -> None:
    waiting = await advance(Script([REFUND_TOASTER]), desk)
    assert waiting.status == "waiting"
    assert refunds(desk.db) == []

    # Asking again before anyone decided changes nothing and does not bother the model.
    again = await advance(Script(), desk, load(desk.db, waiting.id))
    assert again.status == "waiting"
    assert len(approvals.pending(desk.db)) == 1

    assert waiting.approval_id is not None
    approvals.decide(desk.db, waiting.approval_id, approve=True, by="priya")
    done = await advance(Script("Refunded."), desk, load(desk.db, waiting.id))
    assert done.status == "done"
    assert refunds(desk.db) == [("O-5102", "TST-5", 3299)]


async def test_a_refusal_reaches_the_model_with_its_reason(desk: Desk) -> None:
    waiting = await advance(Script([REFUND_TOASTER]), desk)
    assert waiting.approval_id is not None
    approvals.decide(desk.db, waiting.approval_id, approve=False, by="priya", note="no damage seen")
    model = Script("Sorry, we could not approve this.")
    await advance(model, desk, load(desk.db, waiting.id))
    assert "no damage seen" in model.seen[0][-1]["content"]
    assert refunds(desk.db) == []


async def test_other_calls_in_the_same_turn_survive_the_wait(desk: Desk) -> None:
    turn = [call("get_order", order_id="O-5101"), REFUND_TOASTER, call("list_orders")]
    waiting = await advance(Script(turn), desk)
    assert waiting.approval_id is not None
    approvals.decide(desk.db, waiting.approval_id, approve=True, by="priya")
    model = Script("Done.")
    await advance(model, desk, waiting)
    answers = [m["tool_call_id"] for m in model.seen[0] if m["role"] == "tool"]
    assert answers == ["call_1_0", "call_1_1", "call_1_2"]


@pytest.mark.parametrize("fault", ["fails_before", "reply_lost"])
async def test_retries_a_passing_failure_without_doing_it_twice(desk: Desk, fault: Fault) -> None:
    desk.faults = {"give_late_credit": [fault, fault]}
    model = Script([call("give_late_credit", order_id="O-5101")], "Credited.")
    run = await advance(model, desk)
    assert run.retries == 2
    assert run.tool_errors == 0
    assert json.loads(model.seen[1][-1]["content"])["status"] == "credited"
    assert desk.db.execute("SELECT count(*) FROM credits").fetchone()[0] == 1


async def test_a_crash_after_the_action_does_not_repeat_it(desk: Desk) -> None:
    """The refund happened, but the process died before the agent stored the answer."""
    turn = [call("give_late_credit", order_id="O-5101")]
    run = start(desk.customer_id, "test", "prompt", "ticket")
    turn[0]["id"] = "call_1_0"
    run.messages.append({"role": "assistant", "content": "", "tool_calls": turn})
    run.model_calls = 1
    save(desk.db, run)
    desk.call("give_late_credit", {"order_id": "O-5101"}, f"{run.id}:call_1_0")

    model = Script("Credited.")
    done = await advance(model, desk, load(desk.db, run.id))
    assert done.tool_errors == 0
    assert json.loads(model.seen[0][-1]["content"])["status"] == "credited"
    assert desk.db.execute("SELECT count(*) FROM credits").fetchone()[0] == 1


async def test_the_model_is_told_about_its_mistakes(desk: Desk) -> None:
    broken = {"type": "function", "function": {"name": "get_order", "arguments": "{oops"}}
    model = Script(
        [broken],
        [call("get_order", order_id="5101"), call("no_such_tool"), REFUND_BREAD_BIN],
        "I could not do that.",
    )
    run = await advance(model, desk)
    assert run.tool_errors == 4
    seen = [m["content"] for m in model.seen[2] if m["role"] == "tool"]
    assert "not valid JSON" in seen[0]
    assert "order_id" in seen[1]
    assert "no_such_tool" in seen[2]
    assert "shipped, not delivered" in seen[3]


async def test_a_run_that_cannot_finish_goes_to_a_person(desk: Desk) -> None:
    looping = Script(*[[call("list_orders")]] * 4)
    assert (await advance(looping, desk)).status == "handed_off"

    class Down:
        async def complete(self, *_: Any) -> Any:
            raise ModelError("no route to host")

    run = await advance(Down(), desk)
    assert run.status == "handed_off"
    assert "colleague" in run.reply
    rows = desk.db.execute("SELECT category, summary FROM escalations").fetchall()
    assert [r["category"] for r in rows] == ["other", "other"]
    assert "no route to host" in rows[1]["summary"]


def _chat(handler: Any) -> ChatModel:
    return ChatModel("http://llm/v1", "m", first_wait=0.001, transport=httpx.MockTransport(handler))


async def test_model_client_retries_busy_but_not_wrong() -> None:
    answers = [httpx.Response(429), httpx.Response(503)]
    ok = {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 7}}

    def busy(_: httpx.Request) -> httpx.Response:
        return answers.pop(0) if answers else httpx.Response(200, json=ok)

    completion = await _chat(busy).complete([], [])
    assert (completion.message["content"], completion.input_tokens) == ("hi", 7)

    calls = 0

    def wrong(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, text="bad tools")

    with pytest.raises(ModelError, match="bad tools"):
        await _chat(wrong).complete([], [])
    assert calls == 1

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ModelError, match="gave up after 4"):
        await _chat(unreachable).complete([], [])


async def test_works_as_a_real_stdio_server(tmp_path: Path) -> None:
    """The way Claude Desktop, an IDE or any other MCP client would start it."""
    args = ["-m", "countersign.cli", "--db", str(tmp_path / "desk.db"), "serve", "C-103"]
    async with Client(StdioServerParameters(command=sys.executable, args=args)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert len(tools) == 9
        assert tools["refund_items"].annotations is not None
        assert tools["refund_items"].annotations.destructive_hint
        found = await client.call_tool("get_order", {"order_id": "O-5201"})
        assert found.structured_content["days_late"] == 6
        # Another customer's order, asked for directly.
        foreign = await client.call_tool("get_order", {"order_id": "O-5101"})
        assert foreign.is_error


def test_cli_approval_flow(tmp_path: Path) -> None:
    path = str(tmp_path / "desk.db")

    def cli(*args: str) -> str:
        command = [sys.executable, "-m", "countersign.cli", "--db", path, *args]
        return subprocess.run(command, capture_output=True, text=True, check=True).stdout

    from countersign.db import connect

    Desk(connect(path), "C-102", check_first=False).call(
        "refund_items", {"order_id": "O-5102", "skus": ["TST-5"], "reason": "damaged"}
    )
    assert "Refund ₹3299 on O-5102 for Two-slice toaster (damaged)" in cli("approvals")
    cli("approve", "1", "--by", "priya")
    assert "Nothing is waiting" in cli("approvals")
    assert "approval_approved" in cli("audit")
    assert "intact" in cli("audit", "--verify")
