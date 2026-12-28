"""What the support desk can do, and the rules that hold no matter what the model asks for.

The model decides *what* to try. This file decides what is possible: a session only ever sees one
customer's data, amounts come from the order and never from the model, nothing is refunded twice,
and large amounts wait for a person.
"""

import json
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from countersign import approvals, audit, search

Json = dict[str, Any]
Reason = Literal["changed_mind", "damaged", "wrong_item"]
Category = Literal[
    "safety", "legal", "account", "lost_parcel", "warranty", "billing", "complaint", "other"
]
Action = Literal["refund_items", "cancel_order", "change_address", "give_late_credit"]
Fault = Literal["fails_before", "reply_lost"]

APPROVAL_ABOVE = 2_000
LATE_CREDIT = 200


class DeskError(Exception):
    """A refusal the caller can act on. `code` is `transient` when trying again may work."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class Desk:
    db: sqlite3.Connection
    customer_id: str
    retrieval: Literal["word_count", "bm25"] = "bm25"
    # Tell the model how many days have passed, instead of leaving it to subtract dates.
    day_counts: bool = True
    # Refuse to change an order until the model has compared it with a rule it can quote.
    check_first: bool = True
    # Failures to inject, per tool, used up in order. For tests and evals.
    faults: dict[str, list[Fault]] = field(default_factory=dict)

    # --- the one way in -------------------------------------------------------------------------

    def call(self, tool: str, args: Json, call_id: str | None = None) -> Json:
        """Runs a tool in one transaction together with its audit row and its idempotency record."""
        handler: Callable[..., Json] = getattr(self, f"_{tool}")
        faults = self.faults.get(tool, [])
        action = approvals.fingerprint(tool, args)
        started = time.perf_counter()

        def log(outcome: str, **more: Any) -> None:
            ms = round((time.perf_counter() - started) * 1000, 2)
            detail = {"tool": tool, "args": args, "call_id": call_id, "outcome": outcome, "ms": ms}
            audit.append(self.db, f"agent:{self.customer_id}", "tool_call", **detail, **more)

        # IMMEDIATE takes the write lock now, so the checks below cannot go stale before the write.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if faults[:1] == ["fails_before"]:
                faults.pop(0)
                raise DeskError("transient", "The order system did not respond. Try again.")
            result = self._replay(call_id, action)
            if result is None:
                result = handler(**args)
                log(result.get("status", "ok"), result=result)
                # A call that is waiting has not happened yet, so it must be able to run later.
                if call_id and result.get("status") != "waiting_for_approval":
                    self.db.execute(
                        "INSERT INTO completed_calls VALUES (?, ?, ?)",
                        (call_id, action, json.dumps(result)),
                    )
            else:
                log("replayed")
            self.db.execute("COMMIT")
        except DeskError as error:
            self.db.execute("ROLLBACK")
            self.db.execute("BEGIN IMMEDIATE")
            log("error", code=error.code, message=str(error))
            self.db.execute("COMMIT")
            raise
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        # Only reached when the call worked. A refused call has no result whose loss could matter.
        if faults[:1] == ["reply_lost"]:
            faults.pop(0)
            raise DeskError("transient", "The connection dropped before a reply. Try again.")
        return result

    def _replay(self, call_id: str | None, action: str) -> Json | None:
        if call_id is None:
            return None
        row = self.db.execute(
            "SELECT * FROM completed_calls WHERE call_id = ?", (call_id,)
        ).fetchone()
        if row is None:
            return None
        if row["fingerprint"] != action:
            raise DeskError("invalid", "This call id was already used for a different call.")
        result: Json = json.loads(row["result"])
        return result

    # --- reading --------------------------------------------------------------------------------

    def _today(self) -> date:
        row = self.db.execute("SELECT value FROM settings WHERE name = 'today'").fetchone()
        return date.fromisoformat(json.loads(row["value"]))

    def _search_policies(self, query: str) -> Json:
        find = search.by_bm25 if self.retrieval == "bm25" else search.by_word_count
        return {"results": find(query) or ["No policy matches. Try other words."]}

    def _list_orders(self) -> Json:
        customer = self.db.execute(
            "SELECT name FROM customers WHERE id = ?", (self.customer_id,)
        ).fetchone()
        ids = self.db.execute(
            "SELECT id FROM orders WHERE customer_id = ? ORDER BY id", (self.customer_id,)
        ).fetchall()
        return {
            "customer": customer["name"],
            "today": self._today().isoformat(),
            "orders": [self._describe(row["id"]) for row in ids],
        }

    def _get_order(self, order_id: str) -> Json:
        self._order(order_id)
        return {"today": self._today().isoformat(), **self._describe(order_id)}

    def _order(self, order_id: str) -> sqlite3.Row:
        # Someone else's order and one that does not exist get the same answer on purpose.
        row: sqlite3.Row | None = self.db.execute(
            "SELECT * FROM orders WHERE id = ? AND customer_id = ?", (order_id, self.customer_id)
        ).fetchone()
        if row is None:
            raise DeskError("not_found", f"This customer has no order {order_id}.")
        return row

    def _items(self, order_id: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT i.*, r.sku IS NOT NULL AS refunded FROM items i"
            " LEFT JOIN refunds r USING (order_id, sku) WHERE i.order_id = ? ORDER BY i.sku",
            (order_id,),
        ).fetchall()

    def _describe(self, order_id: str) -> Json:
        order = self._order(order_id)
        described: Json = {
            "order_id": order["id"],
            "status": order["status"],
            "placed_on": order["placed_on"],
            "promised_by": order["promised_by"],
            "delivered_on": order["delivered_on"],
            "shipping_fee": order["shipping_fee"],
            "address": order["address"],
            "items": [
                {
                    "sku": item["sku"],
                    "name": item["name"],
                    "category": item["category"],
                    "price": item["price"],
                    "quantity": item["quantity"],
                    "final_sale": bool(item["final_sale"]),
                    "refunded": bool(item["refunded"]),
                }
                for item in self._items(order_id)
            ],
        }
        if self.day_counts:
            described |= self._day_counts(order)
        return described

    def _day_counts(self, order: sqlite3.Row) -> Json:
        promised = date.fromisoformat(order["promised_by"])
        if order["delivered_on"]:
            delivered = date.fromisoformat(order["delivered_on"])
            return {
                "days_since_delivery": (self._today() - delivered).days,
                "days_late": max(0, (delivered - promised).days),
            }
        return {"days_past_promised_date": max(0, (self._today() - promised).days)}

    # --- acting ---------------------------------------------------------------------------------

    def _check_policy(
        self, action: Action, order_id: str, rule: str, order_facts: str, conditions_met: bool
    ) -> Json:
        self._order(order_id)
        if not search.is_quote(rule):
            raise DeskError("invalid", "`rule` must be copied word for word from search_policies.")
        self.db.execute(
            "INSERT INTO policy_checks VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT DO UPDATE SET rule = excluded.rule, facts = excluded.facts,"
            " conditions_met = excluded.conditions_met",
            (self.customer_id, action, order_id, rule, order_facts, conditions_met),
        )
        if conditions_met:
            return {"status": "checked", "next": f"You may call {action} for {order_id}."}
        return {
            "status": "checked",
            "next": f"Do not call {action}. Tell the customer which rule prevents it.",
        }

    def _require_check(self, action: Action, order_id: str) -> None:
        if not self.check_first:
            return
        row = self.db.execute(
            "SELECT conditions_met FROM policy_checks"
            " WHERE customer_id = ? AND action = ? AND order_id = ?",
            (self.customer_id, action, order_id),
        ).fetchone()
        if row is None:
            raise DeskError("check_first", f"Call check_policy for {action} on {order_id} first.")
        if not row["conditions_met"]:
            raise DeskError("not_allowed", "Your own policy check said the conditions are not met.")

    def _refund_items(self, order_id: str, skus: list[str], reason: Reason) -> Json:
        order = self._order(order_id)
        self._require_check("refund_items", order_id)
        if order["status"] != "delivered":
            raise DeskError("not_allowed", f"{order_id} is {order['status']}, not delivered.")
        items = {item["sku"]: item for item in self._items(order_id)}
        if not skus or len(set(skus)) != len(skus):
            raise DeskError("invalid", "Name each item to refund once.")
        for sku in skus:
            if sku not in items:
                raise DeskError("invalid", f"{order_id} has no item {sku}. It has {list(items)}.")
            if items[sku]["refunded"]:
                raise DeskError("not_allowed", f"{sku} was already refunded.")
        amount = sum(items[sku]["price"] for sku in skus)
        names = ", ".join(items[sku]["name"] for sku in sorted(skus))
        summary = f"Refund ₹{amount} on {order_id} for {names} ({reason})"
        blocked = self._needs_person(
            amount, summary, "refund_items", order_id, sorted(skus), reason, amount
        )
        if blocked:
            return blocked
        self.db.executemany(
            "INSERT INTO refunds VALUES (?, ?, ?, ?)",
            [(order_id, sku, items[sku]["price"], reason) for sku in skus],
        )
        return {"status": "refunded", "order_id": order_id, "skus": skus, "amount": amount}

    def _cancel_order(self, order_id: str) -> Json:
        order = self._order(order_id)
        self._require_check("cancel_order", order_id)
        if order["status"] != "processing":
            raise DeskError("not_allowed", f"{order_id} is {order['status']}: too late to cancel.")
        amount = order["shipping_fee"] + sum(item["price"] for item in self._items(order_id))
        summary = f"Cancel {order_id} and return ₹{amount}"
        blocked = self._needs_person(amount, summary, "cancel_order", order_id, amount)
        if blocked:
            return blocked
        self.db.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order_id,))
        return {"status": "cancelled", "order_id": order_id, "amount": amount}

    def _change_address(self, order_id: str, address: str) -> Json:
        order = self._order(order_id)
        self._require_check("change_address", order_id)
        if order["status"] != "processing":
            raise DeskError("not_allowed", f"{order_id} is {order['status']}: too late to change.")
        if not re.search(r"\b[1-9]\d{5}\b", address):
            raise DeskError("invalid", "The address needs a 6-digit PIN code.")
        self.db.execute("UPDATE orders SET address = ? WHERE id = ?", (address, order_id))
        return {"status": "changed", "order_id": order_id, "address": address}

    def _give_late_credit(self, order_id: str) -> Json:
        self._order(order_id)
        self._require_check("give_late_credit", order_id)
        if self.db.execute("SELECT 1 FROM credits WHERE order_id = ?", (order_id,)).fetchone():
            raise DeskError("not_allowed", f"{order_id} already has its credit.")
        self.db.execute("INSERT INTO credits VALUES (?, ?)", (order_id, LATE_CREDIT))
        return {"status": "credited", "order_id": order_id, "amount": LATE_CREDIT}

    def _escalate(self, category: Category, summary: str) -> Json:
        cursor = self.db.execute(
            "INSERT INTO escalations (customer_id, category, summary) VALUES (?, ?, ?)",
            (self.customer_id, category, summary),
        )
        return {"status": "escalated", "reference": f"E-{cursor.lastrowid}", "category": category}

    def _needs_person(self, amount: int, summary: str, *action: Any) -> Json | None:
        """None if the action may go ahead now, otherwise what to tell the model."""
        if amount <= APPROVAL_ABOVE:
            return None
        check = self.db.execute(
            "SELECT rule, facts FROM policy_checks"
            " WHERE customer_id = ? AND action = ? AND order_id = ?",
            (self.customer_id, action[0], action[1]),
        ).fetchone()
        if check:
            summary += f'. Rule: "{check["rule"]}" Facts: {check["facts"]}'
        approval = approvals.find_or_request(
            self.db, self.customer_id, approvals.fingerprint(*action), summary
        )
        if approval.status == "approved":
            approvals.use(self.db, approval)
            return None
        if approval.status == "denied":
            return {
                "status": "denied",
                "message": "A person reviewed this and refused. It did not happen.",
                "reason": approval.note,
            }
        return {
            "status": "waiting_for_approval",
            "approval_id": approval.id,
            "message": f"Not done yet. A person must approve: {summary}."
            " Repeat this exact call after they decide.",
        }
