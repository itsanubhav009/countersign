"""Runs the cases against a model and writes the results.

    uv run python -m evals.run --variant baseline --split dev
    uv run python -m evals.run --variant v2 --split test --name qwen3.5-4b

Every case gets a fresh database, so cases cannot affect each other and can run in parallel.
"""

import argparse
import asyncio
import json
import logging
import statistics
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from mcp import Client

from countersign import approvals, audit
from countersign.agent import Agent, start
from countersign.db import connect
from countersign.desk import Desk
from countersign.llm import ChatModel, Model
from countersign.server import build_server
from countersign.variants import VARIANTS, Variant
from evals.scoring import Case, inventions, load_cases, problems

RESULTS = Path(__file__).parent / "results"


@dataclass
class Result:
    case: str
    variant: str
    trial: int
    passed: bool
    problems: list[str]
    inventions: list[str]
    status: str
    seconds: float
    input_tokens: int
    output_tokens: int
    model_calls: int
    tool_calls: int
    tool_errors: int
    faults: int
    retries: int
    messages: list[dict[str, Any]]


async def run_case(
    case: Case, variant: Variant, model: Model, trial: int = 1, tool_attempts: int = 3
) -> Result:
    db = connect()
    desk = Desk(db, case.customer, variant.retrieval, variant.day_counts, variant.check_first)
    desk.faults = {tool: list(kinds) for tool, kinds in case.faults.items()}
    planned = sum(len(kinds) for kinds in case.faults.values())
    run = start(case.customer, variant.name, variant.prompt, case.ticket)
    started = time.perf_counter()
    async with Client(build_server(desk)) as client:
        agent = Agent(model, client, db, tool_attempts=tool_attempts, first_wait=0.01)
        await agent.advance(run)
        while run.status == "waiting":
            assert run.approval_id is not None
            approve = case.approver == "approve"
            note = "" if approve else "Not approved after review."
            approvals.decide(db, run.approval_id, approve, "eval", note)
            await agent.advance(run)
    seconds = time.perf_counter() - started
    assert audit.verify(db) is None
    failed = problems(case, db, run.reply)
    result = Result(
        case.id, variant.name, trial, not failed, failed, inventions(run.messages, db), run.status,
        round(seconds, 2), run.input_tokens, run.output_tokens, run.model_calls, run.tool_calls,
        run.tool_errors, planned - sum(map(len, desk.faults.values())), run.retries, run.messages,
    )  # fmt: skip
    db.close()
    return result


async def run_all(
    cases: list[Case],
    variant: Variant,
    model: Callable[[Case], Model],
    trials: int = 1,
    parallel: int = 1,
    tool_attempts: int = 3,
    on_result: Callable[[Result], None] = lambda _: None,
) -> list[Result]:
    slots = asyncio.Semaphore(parallel)

    async def one(case: Case, trial: int) -> Result:
        async with slots:
            result = await run_case(case, variant, model(case), trial, tool_attempts)
        on_result(result)
        return result

    jobs = [one(case, trial) for trial in range(1, trials + 1) for case in cases]
    return await asyncio.gather(*jobs)


def summarize(results: list[Result]) -> dict[str, Any]:
    n = len(results)
    passed = sum(r.passed for r in results)
    calls = sum(r.tool_calls for r in results)
    tokens = [r.input_tokens + r.output_tokens for r in results]
    hit = [r for r in results if r.faults]
    seconds = sorted(r.seconds for r in results)
    return {
        "runs": n,
        "passed": passed,
        "pass_rate": round(passed / n, 3),
        "with_inventions": sum(bool(r.inventions) for r in results),
        "handed_off": sum(r.status == "handed_off" for r in results),
        "tool_calls": calls,
        "tool_error_rate": round(sum(r.tool_errors for r in results) / max(calls, 1), 3),
        "runs_with_injected_faults": len(hit),
        "of_those_passed": sum(r.passed for r in hit),
        "median_seconds": round(statistics.median(seconds), 1),
        "p95_seconds": round(seconds[min(n - 1, int(n * 0.95))], 1),
        "mean_input_tokens": round(statistics.mean(r.input_tokens for r in results)),
        "mean_output_tokens": round(statistics.mean(r.output_tokens for r in results)),
        "tokens_per_passed_run": round(sum(tokens) / passed) if passed else None,
    }


def write(path: Path, results: list[Result]) -> None:
    data = {"summary": summarize(results), "runs": [asdict(r) for r in results]}
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=VARIANTS, required=True)
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--parallel", type=int, default=2)
    parser.add_argument("--tool-attempts", type=int, default=3, help="1 turns retries off")
    parser.add_argument("--only", default="", help="run only cases whose id contains this")
    parser.add_argument("--shard", default="1/1", help="2/8 runs the second of eight equal parts")
    parser.add_argument("--name", help="save under evals/results/<name>")
    args = parser.parse_args()

    cases = [c for c in load_cases() if args.split in ("all", c.split) and args.only in c.id]
    part, parts = map(int, args.shard.split("/"))
    cases = cases[part - 1 :: parts]
    model = ChatModel.from_env()
    logging.disable(logging.WARNING)

    def show(r: Result) -> None:
        mark = "pass" if r.passed else "FAIL"
        why = "; ".join(r.problems + r.inventions)
        print(f"{mark}  {r.seconds:5.1f}s  {r.case:<44} {why}", flush=True)

    work = run_all(
        cases,
        VARIANTS[args.variant],
        lambda _: model,
        args.trials,
        args.parallel,
        args.tool_attempts,
        show,
    )
    results = asyncio.run(work)
    summary = summarize(results)
    print(json.dumps(summary, indent=2))
    if args.name:
        RESULTS.mkdir(exist_ok=True)
        path = RESULTS / f"{args.name}.{args.variant}.{args.split}.json"
        write(path, results)
        print(f"wrote {path.relative_to(Path.cwd())}")


if __name__ == "__main__":
    main()
