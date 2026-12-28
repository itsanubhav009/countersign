"""Joins the parts of a sharded run: python -m evals.merge OUT PART [PART ...]"""

import json
import sys
from pathlib import Path

from evals.run import Result, write


def main() -> None:
    out, *parts = map(Path, sys.argv[1:])
    runs = [Result(**run) for part in parts for run in json.loads(part.read_text())["runs"]]
    runs.sort(key=lambda run: (run.case, run.trial))
    if len({(run.case, run.trial) for run in runs}) != len(runs):
        raise SystemExit("two parts contain the same case")
    write(out, runs)
    print(json.dumps(json.loads(out.read_text())["summary"], indent=2))


if __name__ == "__main__":
    main()
