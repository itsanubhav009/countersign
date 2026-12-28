"""The agent loop.

Its whole state is the list of messages. Work left to do is worked out from that list: any tool
call without an answer is still open. So a run that stopped, whether to wait for a person or
because the process died, continues with the same code path as one that never stopped.
"""

import asyncio
import json
import random
import sqlite3
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, cast

from mcp import Client
from mcp.types import RequestParamsMeta, TextContent, Tool

from countersign.llm import Message, Model, ModelError
from countersign.server import CALL_ID

Status = Literal["running", "waiting", "done", "handed_off"]
HANDED_OFF = (
    "Thank you for writing to us. A colleague will look at this and get back to you personally."
)


@dataclass
class Run:
    customer_id: str
    variant: str
    messages: list[Message]
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: Status = "running"
    approval_id: int | None = None
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    retries: int = 0

    @property
    def reply(self) -> str:
        return str(self.messages[-1]["content"]) if self.status in ("done", "handed_off") else ""


def save(db: sqlite3.Connection, run: Run) -> None:
    db.execute(
        "INSERT INTO runs VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT (id) DO UPDATE SET status = excluded.status, state = excluded.state",
        (run.id, run.customer_id, run.variant, run.status, json.dumps(asdict(run))),
    )


def load(db: sqlite3.Connection, run_id: str) -> Run:
    row = db.execute("SELECT state FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise KeyError(f"no run {run_id}")
    return Run(**json.loads(row["state"]))


def start(customer_id: str, variant: str, prompt: str, ticket: str) -> Run:
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": ticket}]
    return Run(customer_id, variant, messages)


def open_calls(messages: list[Message]) -> list[Message]:
    """Tool calls in the latest model message that have no answer yet."""
    answered = {m["tool_call_id"] for m in messages if m["role"] == "tool"}
    for message in reversed(messages):
        if message["role"] == "assistant":
            return [c for c in message.get("tool_calls", []) if c["id"] not in answered]
    return []


def _as_function(tool: Tool) -> Message:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.input_schema,
        },
    }


@dataclass
class Agent:
    model: Model
    client: Client
    db: sqlite3.Connection
    max_model_calls: int = 12
    tool_attempts: int = 3
    first_wait: float = 0.2

    async def advance(self, run: Run) -> Run:
        """Works until the ticket is answered, or a person has to decide something."""
        tools = [_as_function(tool) for tool in (await self.client.list_tools()).tools]
        run.status, run.approval_id = "running", None
        while run.status == "running":
            calls = open_calls(run.messages)
            if calls:
                await self._answer(run, calls[0])
            elif run.model_calls >= self.max_model_calls:
                await self._hand_off(run, "The agent did not finish within its step limit.")
            else:
                await self._think(run, tools)
            save(self.db, run)
        return run

    async def _think(self, run: Run, tools: list[Message]) -> None:
        run.model_calls += 1
        try:
            completion = await self.model.complete(run.messages, tools)
        except ModelError as error:
            await self._hand_off(run, f"The model was unavailable: {error}")
            return
        run.input_tokens += completion.input_tokens
        run.output_tokens += completion.output_tokens
        message = completion.message
        # Our own ids: servers may leave them out or reuse them, and they key idempotency.
        for n, call in enumerate(message.get("tool_calls", [])):
            call["id"] = f"call_{run.model_calls}_{n}"
        if not message.get("tool_calls") and not message["content"].strip():
            await self._hand_off(run, "The model returned an empty answer.")
            return
        run.messages.append(message)
        if not message.get("tool_calls"):
            run.status = "done"

    async def _answer(self, run: Run, call: Message) -> None:
        name = call["function"]["name"]
        run.tool_calls += 1
        try:
            args = json.loads(call["function"]["arguments"] or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments must be an object")
        except ValueError as error:
            # Also repaired in the history, because some servers reject malformed JSON there.
            call["function"]["arguments"] = "{}"
            run.tool_errors += 1
            self._add_result(run, call, f"The arguments were not valid JSON: {error}")
            return
        failed, text = await self._call(run, name, args, f"{run.id}:{call['id']}")
        if failed:
            run.tool_errors += 1
        elif (waiting := _waiting_for(text)) is not None:
            # No answer is added, so the call stays open and is made again on resume.
            run.status, run.approval_id = "waiting", waiting
            return
        self._add_result(run, call, text)

    async def _call(
        self, run: Run, name: str, args: dict[str, Any], call_id: str
    ) -> tuple[bool, str]:
        """Repeats calls that failed for a passing reason. The call id makes repeating safe."""
        meta = cast(RequestParamsMeta, {CALL_ID: call_id})
        for attempt in range(1, self.tool_attempts + 1):
            result = await self.client.call_tool(name, args, meta=meta)
            text = "\n".join(c.text for c in result.content if isinstance(c, TextContent))
            passing = result.is_error and _field(text, "error") == "transient"
            if not passing or attempt == self.tool_attempts:
                break
            run.retries += 1
            await asyncio.sleep(self.first_wait * 2 ** (attempt - 1) * random.uniform(0.5, 1.5))
        return bool(result.is_error), text

    def _add_result(self, run: Run, call: Message, text: str) -> None:
        run.messages.append({"role": "tool", "tool_call_id": call["id"], "content": text})

    async def _hand_off(self, run: Run, why: str) -> None:
        """A ticket is never dropped: when the agent cannot finish, a person gets it."""
        args = {"category": "other", "summary": why}
        await self._call(run, "escalate", args, f"{run.id}:hand-off")
        run.messages.append({"role": "assistant", "content": HANDED_OFF})
        run.status = "handed_off"


def _field(text: str, name: str) -> Any:
    """One field of a tool's JSON answer. Errors have a short prefix before the JSON."""
    try:
        return json.loads(text[text.index("{") :]).get(name)
    except ValueError:
        return None


def _waiting_for(text: str) -> int | None:
    if _field(text, "status") != "waiting_for_approval":
        return None
    return int(_field(text, "approval_id"))
