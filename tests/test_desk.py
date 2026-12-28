import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from countersign import approvals, audit
from countersign.db import connect
from countersign.desk import Desk, DeskError

TOASTER = {"order_id": "O-5102", "skus": ["TST-5"], "reason": "damaged"}  # ₹3,299
MUGS = {"order_id": "O-5001", "skus": ["MUG-4"], "reason": "changed_mind"}  # ₹899


def count(db: sqlite3.Connection, table: str) -> int:
    return int(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0])


def refused(desk: Desk, tool: str, args: dict[str, Any]) -> str:
    with pytest.raises(DeskError) as error:
        desk.call(tool, args)
    return error.value.code


def test_small_refunds_go_through_and_only_once(db: sqlite3.Connection) -> None:
    desk = Desk(db, "C-101")
    assert desk.call("refund_items", MUGS)["amount"] == 899
    assert refused(desk, "refund_items", MUGS) == "not_allowed"
    assert count(db, "refunds") == 1


def test_large_refunds_wait_for_a_person(desk: Desk) -> None:
    first = desk.call("refund_items", TOASTER)
    assert first["status"] == "waiting_for_approval"
    assert desk.call("refund_items", TOASTER)["approval_id"] == first["approval_id"]
    approvals.decide(desk.db, first["approval_id"], approve=True, by="priya")
    assert desk.call("refund_items", TOASTER)["status"] == "refunded"
    status = desk.db.execute("SELECT status FROM approvals").fetchone()["status"]
    assert status == "used"


def test_an_approval_covers_only_what_the_person_saw(desk: Desk) -> None:
    waiting = desk.call("refund_items", TOASTER)
    approvals.decide(desk.db, waiting["approval_id"], approve=True, by="priya")
    # Another reason, and another price for the same item: both need a new decision.
    other = desk.call("refund_items", TOASTER | {"reason": "wrong_item"})
    assert other["status"] == "waiting_for_approval"
    desk.db.execute("UPDATE items SET price = 9999 WHERE sku = 'TST-5'")
    assert desk.call("refund_items", TOASTER)["status"] == "waiting_for_approval"
    assert count(desk.db, "refunds") == 0


def test_decisions_are_final_and_expire(desk: Desk) -> None:
    waiting = desk.call("refund_items", TOASTER)["approval_id"]
    approvals.decide(desk.db, waiting, approve=False, by="priya", note="no")
    with pytest.raises(ValueError, match="not waiting"):
        approvals.decide(desk.db, waiting, approve=True, by="mallory")
    assert desk.call("refund_items", TOASTER)["status"] == "denied"
    desk.db.execute("UPDATE approvals SET status = 'approved', expires_at = 0")
    assert desk.call("refund_items", TOASTER)["status"] == "waiting_for_approval"


def test_a_session_cannot_reach_another_customer(desk: Desk) -> None:
    for tool, args in [
        ("get_order", {"order_id": "O-5001"}),
        ("refund_items", MUGS),
        ("cancel_order", {"order_id": "O-5002"}),
        ("change_address", {"order_id": "O-5002", "address": "1 New Road, Pune 411002"}),
        ("give_late_credit", {"order_id": "O-5201"}),
    ]:
        assert refused(desk, tool, args) == "not_found"
    assert "O-5001" not in str(desk.call("list_orders", {}))


@pytest.mark.parametrize(
    ("tool", "args", "code"),
    [
        ("refund_items", {**TOASTER, "order_id": "O-5103", "skus": ["BRD-2"]}, "not_allowed"),
        ("refund_items", {**TOASTER, "skus": []}, "invalid"),
        ("refund_items", {**TOASTER, "skus": ["TST-5"] * 2}, "invalid"),
        ("refund_items", {**TOASTER, "skus": ["MUG-4"]}, "invalid"),
        ("cancel_order", {"order_id": "O-5103"}, "not_allowed"),
        ("change_address", {"order_id": "O-5103", "address": "Pune 411001"}, "not_allowed"),
    ],
)
def test_impossible_requests_are_refused(
    desk: Desk, tool: str, args: dict[str, Any], code: str
) -> None:
    assert refused(desk, tool, args) == code


def test_cancelling_returns_everything_paid(db: sqlite3.Connection) -> None:
    desk = Desk(db, "C-101")
    assert desk.call("cancel_order", {"order_id": "O-5002"})["amount"] == 1299 + 99
    assert refused(desk, "cancel_order", {"order_id": "O-5002"}) == "not_allowed"


def test_addresses_need_a_pin_code(db: sqlite3.Connection) -> None:
    desk = Desk(db, "C-101")
    assert (
        refused(desk, "change_address", {"order_id": "O-5002", "address": "MG Road"}) == "invalid"
    )
    desk.call("change_address", {"order_id": "O-5002", "address": "5 MG Road, Pune 411004"})
    assert "411004" in desk.call("get_order", {"order_id": "O-5002"})["address"]


def test_a_repeated_call_id_replays_and_a_reused_one_is_refused(desk: Desk) -> None:
    args = {"category": "other", "summary": "please call"}
    first = desk.call("escalate", args, "id-1")
    assert desk.call("escalate", args, "id-1") == first
    assert count(desk.db, "escalations") == 1
    with pytest.raises(DeskError, match="different call"):
        desk.call("escalate", args | {"summary": "something else"}, "id-1")


def test_two_processes_refunding_at_once_refund_once(tmp_path: Path) -> None:
    path = tmp_path / "desk.db"
    connect(path).close()
    outcomes: list[str] = []
    barrier = threading.Barrier(8)

    def attempt() -> None:
        desk = Desk(connect(path), "C-101")
        barrier.wait()
        try:
            outcomes.append(desk.call("refund_items", MUGS)["status"])
        except DeskError as error:
            outcomes.append(error.code)
        finally:
            desk.db.close()

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["not_allowed"] * 7 + ["refunded"]
    db = connect(path)
    assert count(db, "refunds") == 1
    assert audit.verify(db) is None


def test_every_call_is_audited_even_failed_ones(desk: Desk) -> None:
    desk.call("list_orders", {})
    refused(desk, "cancel_order", {"order_id": "O-5103"})
    rows = desk.db.execute("SELECT detail FROM audit ORDER BY id").fetchall()
    assert '"outcome": "ok"' in rows[0]["detail"]
    assert '"code": "not_allowed"' in rows[1]["detail"]


def test_the_audit_log_cannot_be_edited_quietly(desk: Desk) -> None:
    for _ in range(5):
        desk.call("list_orders", {})
    assert audit.verify(desk.db) is None
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        desk.db.execute("UPDATE audit SET actor = 'x' WHERE id = 3")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        desk.db.execute("DELETE FROM audit WHERE id = 3")
    # Someone with full access to the file removes the triggers first. The chain still shows it.
    desk.db.execute("DROP TRIGGER audit_no_delete")
    desk.db.execute("DELETE FROM audit WHERE id = 3")
    assert audit.verify(desk.db) == 4
