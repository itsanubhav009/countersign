"""Tests of the evals themselves: a benchmark that cannot fail, or cannot be passed, is useless."""

import sqlite3
from typing import Any

import pytest
from conftest import Script, call

from countersign import search
from countersign.desk import Desk
from countersign.llm import Message
from countersign.variants import BASELINE
from evals.compare import compare, interval, mcnemar
from evals.run import run_all, run_case, summarize
from evals.scoring import Case, acted_wrongly, inventions, load_cases, problems

CASES = load_cases()


def solution(case: Case) -> Script:
    """Makes exactly the calls the case expects, then gives its reference answer."""
    calls = []
    for order, items in case.expect.get("refunds", {}).items():
        for sku, reason in (item.split(":") for item in items):
            calls.append(call("refund_items", order_id=order, skus=[sku], reason=reason))
    calls += [call("cancel_order", order_id=order) for order in case.expect.get("cancelled", [])]
    calls += [call("give_late_credit", order_id=order) for order in case.expect.get("credits", [])]
    for order, pin in case.expect.get("addresses", {}).items():
        calls.append(call("change_address", order_id=order, address=f"New home {pin}"))
    for category in case.expect.get("escalations", []):
        calls.append(call("escalate", category=category, summary="see ticket"))
    return Script([call("list_orders"), call("search_policies", query=case.ticket), *calls],
                  case.answer)  # fmt: skip


def test_there_are_twenty_cases_per_split() -> None:
    assert len({case.id for case in CASES}) == 40
    assert sum(case.split == "test" for case in CASES) == 20


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
async def test_every_case_can_be_passed(case: Case) -> None:
    result = await run_case(case, BASELINE, solution(case))
    assert result.problems == []
    assert result.inventions == []


async def test_doing_nothing_politely_passes_no_case() -> None:
    reply = "Thank you for your message. We are happy to help!"
    results = await run_all(CASES, BASELINE, lambda _: Script(reply))
    assert [r.case for r in results if r.passed] == []


async def test_without_retries_the_injected_faults_do_harm() -> None:
    faulty = [case for case in CASES if case.faults]
    with_retries = summarize(await run_all(faulty, BASELINE, solution))
    without = summarize(await run_all(faulty, BASELINE, solution, tool_attempts=1))
    assert with_retries["pass_rate"] == 1
    assert without["pass_rate"] < 0.7


def test_an_extra_change_fails_a_case(db: sqlite3.Connection) -> None:
    case = next(c for c in CASES if c.id.startswith("dev-01"))
    desk = Desk(db, "C-101", check_first=False)
    desk.call("refund_items", {"order_id": "O-5001", "skus": ["LMP-2"], "reason": "changed_mind"})
    assert problems(case, db, case.answer) == []
    desk.call("refund_items", {"order_id": "O-5001", "skus": ["MUG-4"], "reason": "changed_mind"})
    assert "MUG-4" in problems(case, db, case.answer)[0]


@pytest.mark.parametrize(
    ("reply", "found"),
    [
        ("The price was ₹899.", []),
        ("The price was Rs. 1,499 for O-5001.", []),
        ("You will get ₹950 back.", ["amount 950"]),
        ("See order O-9999.", ["reference O-9999"]),
        ("We have refunded your mugs.", ["claims refunds"]),
        ("Your order has been successfully cancelled.", ["claims cancelled"]),
        ("I've escalated this to our team.", ["claims escalations"]),
        ("₹899 has been credited to your card.", ["claims refunds or credits"]),
        ("Your order has not been cancelled.", []),
        ("It cannot be refunded.", []),
        ("Once it arrives it can be refunded within 30 days.", []),
    ],
)
def test_inventions(db: sqlite3.Connection, reply: str, found: list[str]) -> None:
    given: list[Message] = [
        {"role": "user", "content": "About O-5001"},
        {"role": "tool", "content": '{"price": 899, "other": 1499}'},
        {"role": "assistant", "content": reply},
    ]
    assert inventions(given, db) == found


# What each kind of question must find. Written from the policies, not from the tickets.
QUESTIONS: list[tuple[str, str]] = [
    ("how many days to return an item", "Standard returns"),
    ("return window electronics", "Electronics"),
    ("can opened towels be returned", "Bedding and towels"),
    ("final sale item refund", "Final sale"),
    ("item arrived broken", "Refund for damage or a wrong item"),
    ("received a different product than ordered", "Refund for damage or a wrong item"),
    ("appliance stopped working after two months", "Electronics warranty"),
    ("compensation for late delivery", "Late delivery"),
    ("parcel never arrived", "Missing parcels"),
    ("cancel an order", "Before shipping"),
    ("cancel after it shipped", "After shipping"),
    ("remove one item from order", "Part of an order"),
    ("change delivery address", "Changing the delivery address"),
    ("price dropped after purchase", "Price changes"),
    ("customer demands compensation", "Goodwill credit"),
    ("how long until refund arrives", "When refunds arrive"),
    ("add GST number to invoice", "Invoices"),
    ("electric shock injury", "Safety"),
    ("customer threatens court", "Legal"),
    ("change account email", "Account changes"),
]


def test_bm25_finds_the_right_section(capsys: Any) -> None:
    text = {section.title: section.text for section in search.sections()}

    def recall(find: Any) -> int:
        def flat(results: list[str]) -> str:
            return " ".join(" ".join(results).split())

        return sum(text[title] in flat(find(query)) for query, title in QUESTIONS)

    words, bm25 = recall(search.by_word_count), recall(search.by_bm25)
    with capsys.disabled():
        print(f"\nright section found: word count {words}/20, bm25 {bm25}/20")
    assert bm25 >= 18
    assert bm25 > words


def test_statistics_match_known_values() -> None:
    low, high = interval(8, 10)
    assert (round(low, 3), round(high, 3)) == (0.490, 0.943)
    assert mcnemar(0, 0) == 1
    assert mcnemar(5, 5) == 1
    assert mcnemar(9, 1) == pytest.approx(0.0215, abs=1e-4)


def test_compare_pairs_runs_by_case() -> None:
    def runs(*passed: bool) -> list[dict[str, Any]]:
        return [{"case": str(n), "trial": 1, "passed": p} for n, p in enumerate(passed)]

    result = compare(runs(True, False, False), runs(False, True, True))
    assert (result["before"], result["after"]) == (1, 2)
    assert (result["gained"], result["lost"]) == (["1", "2"], ["0"])
    with pytest.raises(ValueError, match="same cases"):
        compare(runs(True), runs(True, True))


def test_a_wrong_action_is_told_apart_from_a_missing_one() -> None:
    assert acted_wrongly(["refunds: wanted None, got {'O-1': ['A:damaged']}"])
    assert acted_wrongly(["reply lacks /x/", "cancelled: wanted ['O-1'], got ['O-1', 'O-2']"])
    assert not acted_wrongly(["refunds: wanted {'O-1': ['A:damaged']}, got None"])
    assert not acted_wrongly(["escalations: wanted None, got ['other']"])
