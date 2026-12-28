import json
import sqlite3
from collections.abc import Iterator
from typing import Any

import pytest

from countersign.db import connect
from countersign.desk import Desk
from countersign.llm import Completion, Message


@pytest.fixture
def db() -> Iterator[sqlite3.Connection]:
    connection = connect()
    yield connection
    connection.close()


@pytest.fixture
def desk(db: sqlite3.Connection) -> Desk:
    return Desk(db, "C-102", check_first=False)


def call(name: str, **args: Any) -> Message:
    function = {"name": name, "arguments": json.dumps(args)}
    return {"type": "function", "function": function}


class Script:
    """A model that says what it is told to, one entry per turn: a reply, or tool calls."""

    def __init__(self, *turns: str | list[Message]) -> None:
        self.turns = list(turns)
        self.seen: list[list[Message]] = []

    async def complete(self, messages: list[Message], tools: list[Message]) -> Completion:
        self.seen.append(json.loads(json.dumps(messages)))
        turn = self.turns.pop(0)
        if isinstance(turn, str):
            return Completion({"role": "assistant", "content": turn}, 10, 5)
        return Completion({"role": "assistant", "content": "", "tool_calls": turn}, 10, 5)
