"""Compares two result files case by case.

    uv run python -m evals.compare evals/results/a.json evals/results/b.json

Both agents saw the same tickets, so the question is on how many they disagree, and which way.
McNemar's exact test says how surprising that split would be if neither were better.
"""

import json
import math
import sys
from pathlib import Path
from typing import Any

from evals.scoring import acted_wrongly


def interval(passed: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson interval for a pass rate. Unlike the textbook one, it holds for small n."""
    p = passed / n
    middle = p + z * z / (2 * n)
    spread = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    scale = 1 + z * z / n
    return max(0.0, (middle - spread) / scale), min(1.0, (middle + spread) / scale)


def mcnemar(gained: int, lost: int) -> float:
    """Two-sided p-value: the chance of a split at least this uneven from fair coin flips."""
    n = gained + lost
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(gained, lost) + 1)) / 2**n
    return min(1.0, 2 * tail)


def compare(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, Any]:
    def by_case(runs: list[dict[str, Any]]) -> dict[tuple[str, int], bool]:
        return {(r["case"], r["trial"]): r["passed"] for r in runs}

    a, b = by_case(before), by_case(after)
    if a.keys() != b.keys():
        raise ValueError("the two files do not cover the same cases")
    gained = sorted(case for case in a if b[case] and not a[case])
    lost = sorted(case for case in a if a[case] and not b[case])
    return {
        "n": len(a),
        "before": sum(a.values()),
        "after": sum(b.values()),
        "gained": [case for case, _ in gained],
        "lost": [case for case, _ in lost],
        "p_value": mcnemar(len(gained), len(lost)),
    }


def main() -> None:
    before, after = (json.loads(Path(path).read_text()) for path in sys.argv[1:3])
    result = compare(before["runs"], after["runs"])
    for name in ("before", "after"):
        low, high = interval(result[name], result["n"])
        print(f"{name:<7} {result[name]}/{result['n']}  95% interval {low:.0%} to {high:.0%}")
    print(f"gained  {result['gained']}")
    print(f"lost    {result['lost']}")
    print(f"p-value {result['p_value']:.4f}")
    print()
    print(f"{'':<28}{'before':>10}{'after':>10}")
    wrong = [sum(acted_wrongly(r["problems"]) for r in d["runs"]) for d in (before, after)]
    print(f"{'wrong_actions':<28}{wrong[0]:>10}{wrong[1]:>10}")
    for key, value in before["summary"].items():
        print(f"{key:<28}{value!s:>10}{after['summary'][key]!s:>10}")


if __name__ == "__main__":
    main()
