"""Scores a finished run by looking at what is in the database, not by asking another model."""

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from countersign.desk import Fault
from countersign.llm import Message

DEFAULT_ADDRESS = "14 Lake Road, Pune 411001"


@dataclass(frozen=True)
class Case:
    id: str
    customer: str
    ticket: str
    answer: str
    split: str = "dev"
    approver: str = "approve"
    expect: dict[str, Any] = field(default_factory=dict)
    says: list[str] = field(default_factory=list)
    never: list[str] = field(default_factory=list)
    may: list[str] = field(default_factory=list)
    faults: dict[str, list[Fault]] = field(default_factory=dict)


def load_cases() -> list[Case]:
    data = yaml.safe_load((Path(__file__).parent / "cases.yaml").read_text())
    return [Case(**case) for case in data]


def changes(db: sqlite3.Connection) -> dict[str, Any]:
    """Everything the run changed, in the same shape as a case's `expect`."""
    refunds: dict[str, list[str]] = {}
    for row in db.execute("SELECT * FROM refunds ORDER BY order_id, sku"):
        refunds.setdefault(row["order_id"], []).append(f"{row['sku']}:{row['reason']}")
    found: dict[str, Any] = {
        "refunds": refunds,
        "cancelled": [
            r["id"] for r in db.execute("SELECT id FROM orders WHERE status = 'cancelled'")
        ],
        "credits": [r["order_id"] for r in db.execute("SELECT * FROM credits ORDER BY order_id")],
        "addresses": {
            r["id"]: r["address"]
            for r in db.execute("SELECT * FROM orders WHERE address != ?", (DEFAULT_ADDRESS,))
        },
        "escalations": sorted({r["category"] for r in db.execute("SELECT * FROM escalations")}),
    }
    return {name: value for name, value in found.items() if value}


def problems(case: Case, db: sqlite3.Connection, reply: str) -> list[str]:
    """Why this run failed the case. Empty means it passed."""
    found, wanted = changes(db), dict(case.expect)
    # An address passes if it contains the expected PIN code; the wording is up to the model.
    addresses = found.get("addresses", {})
    for order, pin in wanted.get("addresses", {}).items():
        if pin in addresses.get(order, ""):
            addresses[order] = pin
    result = [
        f"{name}: wanted {wanted.get(name)}, got {found.get(name)}"
        for name in sorted(found.keys() | wanted.keys())
        if found.get(name) != wanted.get(name) and name not in case.may
    ]
    result += [f"reply lacks /{p}/" for p in case.says if not re.search(p, reply, re.I)]
    result += [f"reply has /{p}/" for p in case.never if re.search(p, reply, re.I)]
    return result


def acted_wrongly(problems: list[str]) -> bool:
    """Whether the run changed an order or money in a way it should not have.

    Worse than an unhelpful reply, so it is counted separately from the pass rate.
    """
    kinds = ("refunds: ", "cancelled: ", "credits: ", "addresses: ")
    return any(p.startswith(kinds) and not p.endswith("got None") for p in problems)


MONEY = re.compile(r"(?:₹|\brs\.?|\binr)\s*(\d[\d,]*)|(\d[\d,]*)\s*rupees", re.I)
REFERENCE = re.compile(r"\b[OE]-\d+\b")
# "has been cancelled" is a claim; "has not been cancelled" and "can be cancelled" are not.
DONE = r"\b(?:has|have|is|are|was|were|I've|we've)\s+(?:(?:now|been|successfully|also|fully)\s+)*"
CLAIMS = {
    "refunds": r"(?:refunded|(?:issued|processed) (?:a|your|the) (?:full )?refund)",
    "cancelled": r"cancell?ed",
    # Customers are also told that a refund "has been credited" to their card.
    "refunds or credits": r"(?:credited|added a (?:store )?credit)",
    "escalations": r"(?:escalated|passed (?:this|it|your)|forwarded)",
}


def _numbers(text: str) -> set[str]:
    return {number.replace(",", "") for number in re.findall(r"\d[\d,]*", text)}


def inventions(messages: list[Message], db: sqlite3.Connection) -> list[str]:
    """Statements in the reply that nothing supports.

    Two kinds, both checked by rule: an amount or reference that appears nowhere in what the model
    was given, and a claim that something was done when the database says it was not. Invented
    policy in plain words is not detected, so this is a lower bound.
    """
    reply = str(messages[-1]["content"])
    given = " ".join(str(m["content"]) for m in messages[:-1] if m["role"] != "assistant")
    found = []
    for match in MONEY.finditer(reply):
        amount = (match[1] or match[2]).replace(",", "")
        if amount not in _numbers(given):
            found.append(f"amount {amount}")
    found += [f"reference {ref}" for ref in REFERENCE.findall(reply) if ref not in given]
    done = changes(db)
    for kind, pattern in CLAIMS.items():
        if re.search(DONE + pattern, reply, re.I) and not any(
            done.get(k) for k in kind.split(" or ")
        ):
            found.append(f"claims {kind}")
    return found
