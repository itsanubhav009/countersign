"""A person's decision about one exact action.

An approval is tied to a fingerprint of the action, including the amount the server worked out.
Approving "refund the toaster, 3,299 rupees" therefore cannot be spent on anything else. It works
once, and it expires.
"""

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from countersign import audit

VALID_FOR_SECONDS = 24 * 3600


@dataclass(frozen=True)
class Approval:
    id: int
    customer_id: str
    summary: str
    status: str
    note: str | None


def fingerprint(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _to_approval(row: sqlite3.Row) -> Approval:
    return Approval(row["id"], row["customer_id"], row["summary"], row["status"], row["note"])


def find_or_request(
    db: sqlite3.Connection, customer_id: str, action: str, summary: str
) -> Approval:
    """The current decision on this action, or a new pending request for one."""
    row = db.execute(
        "SELECT * FROM approvals WHERE customer_id = ? AND fingerprint = ? AND status != 'used'"
        " AND expires_at > ? ORDER BY id DESC LIMIT 1",
        (customer_id, action, time.time()),
    ).fetchone()
    if row:
        return _to_approval(row)
    cursor = db.execute(
        "INSERT INTO approvals (customer_id, fingerprint, summary, expires_at)"
        " VALUES (?, ?, ?, ?) RETURNING *",
        (customer_id, action, summary, time.time() + VALID_FOR_SECONDS),
    )
    approval = _to_approval(cursor.fetchone())
    audit.append(db, "system", "approval_requested", approval=approval.id, summary=summary)
    return approval


def use(db: sqlite3.Connection, approval: Approval) -> None:
    """Spends it. Runs in the same transaction as the action, so neither happens alone."""
    db.execute("UPDATE approvals SET status = 'used' WHERE id = ?", (approval.id,))


def pending(db: sqlite3.Connection) -> list[Approval]:
    rows = db.execute(
        "SELECT * FROM approvals WHERE status = 'pending' AND expires_at > ? ORDER BY id",
        (time.time(),),
    )
    return [_to_approval(row) for row in rows]


def decide(
    db: sqlite3.Connection, approval_id: int, approve: bool, by: str, note: str = ""
) -> None:
    status = "approved" if approve else "denied"
    db.execute("BEGIN IMMEDIATE")
    try:
        # `status = 'pending'` in the WHERE clause: the first decision stands.
        changed = db.execute(
            "UPDATE approvals SET status = ?, decided_by = ?, note = ?"
            " WHERE id = ? AND status = 'pending' AND expires_at > ?",
            (status, by, note or None, approval_id, time.time()),
        ).rowcount
        if not changed:
            raise ValueError(f"approval {approval_id} is not waiting for a decision")
        audit.append(db, by, f"approval_{status}", approval=approval_id, note=note)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
