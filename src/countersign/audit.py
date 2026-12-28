"""An append-only log where every row carries a hash of the row before it.

SQL triggers stop ordinary edits. The chain is for the edits that get around them: changing or
removing any row breaks every hash after it, and `verify` finds the first broken one.
"""

import hashlib
import json
import sqlite3
import time
from typing import Any

START = "0" * 64


def _hash(previous: str, at: float, actor: str, event: str, detail: str) -> str:
    row = json.dumps([previous, at, actor, event, detail], ensure_ascii=False)
    return hashlib.sha256(row.encode()).hexdigest()


def append(db: sqlite3.Connection, actor: str, event: str, **detail: Any) -> None:
    """Must run inside a write transaction, so two writers cannot continue from the same row."""
    last = db.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    previous = last["hash"] if last else START
    at = time.time()
    text = json.dumps(detail, ensure_ascii=False, sort_keys=True)
    db.execute(
        "INSERT INTO audit (at, actor, event, detail, previous, hash) VALUES (?, ?, ?, ?, ?, ?)",
        (at, actor, event, text, previous, _hash(previous, at, actor, event, text)),
    )


def verify(db: sqlite3.Connection) -> int | None:
    """The id of the first row that does not fit the chain, or None if all of them do."""
    previous = START
    for row in db.execute("SELECT * FROM audit ORDER BY id"):
        expected = _hash(previous, row["at"], row["actor"], row["event"], row["detail"])
        if row["previous"] != previous or row["hash"] != expected:
            return int(row["id"])
        previous = row["hash"]
    return None
