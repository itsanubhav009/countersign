# Countersign

A customer-support agent and its **MCP server**, built around one question: what has to be true before
you let a model move money? Risky actions wait for a person, the server refuses to act without a quoted
rule, every call goes into a tamper-evident audit log, and each version of the agent is measured on 40
cases.

## Results

Three versions of the agent on 20 tickets that were never used for tuning. The model is Qwen3.5-4B, a
small open model, running on free GitHub machines.

| | Tickets solved | Wrong refunds, credits or cancellations |
|---|---|---|
| **baseline**: one-line prompt, simple search | 10 of 20 | on 4 tickets |
| **v2**: careful prompt, better search | 12 of 20 | on **7** tickets |
| **v3**: v2 plus a check that the server enforces | **16 of 20** | on **0** tickets |

v3 against baseline: 6 tickets gained, none lost, p = 0.03 (McNemar's exact test).

**The better prompt made the agent more dangerous.** v2 solved more tickets because it acted more, also
when it should not have. In v3 the model has to call `check_policy` with the rule, copied word for word,
and the order's own numbers. Its prompt says so, and on 8 of 20 tickets it tried to act without checking
anyway. The server refused each time, and in 3 of those cases the action would have been wrong.

Method, costs and limits are in [docs/EVALS.md](docs/EVALS.md).

## What it guarantees

These hold whatever the model does, because they are code in the server:

| Guarantee | How |
|---|---|
| A refund or cancellation above ₹2,000 needs a person | the call stops, and continues after the decision |
| An approval covers one exact action, once | it is tied to a hash of the action and its amount |
| A repeated call acts once | the result is stored under the call's id, in the same transaction |
| No refund on another customer's order | the customer is fixed at start and is not a tool argument |
| No made-up amounts | the server works them out from the order |
| Edits to the audit log show | each row holds the hash of the row before |

[docs/DESIGN.md](docs/DESIGN.md) explains each one and says what it does not cover.

## Try it

You need [uv](https://docs.astral.sh/uv/). The tests need no model and no API key.

```bash
git clone https://github.com/itsanubhav009/countersign && cd countersign
uv sync
uv run python -m pytest
```

**In an MCP client** such as Claude Desktop, as customer C-102 of the fictional shop:

```json
{
  "mcpServers": {
    "countersign": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/countersign", "countersign", "serve", "C-102"]
    }
  }
}
```

Ask it to return the toaster from order O-5102. At ₹3,299 it has to wait for you:

```bash
uv run countersign approvals          # the request, with the rule and the facts behind it
uv run countersign approve 1          # or: deny 1 --note "..."
uv run countersign audit --verify
```

**With its own agent** and any OpenAI-compatible model:

```bash
export COUNTERSIGN_BASE_URL=http://127.0.0.1:8099/v1 COUNTERSIGN_MODEL=local   # e.g. llama-server
uv run countersign ask C-102 "I changed my mind about the toaster. Can I return it?"
uv run countersign resume <run id>    # after a decision, or after a crash
```

`COUNTERSIGN_API_KEY` is for hosted models. `COUNTERSIGN_EXTRA` holds extra request fields as JSON. Its
default turns off thinking in llama.cpp, so set it to `{}` for services that reject unknown fields.

**The evals**, with the same settings or for free on GitHub:

```bash
uv run python -m evals.run --variant v3 --split test --name my-model
gh workflow run evals.yml             # in a fork
```

## Read next

[docs/DESIGN.md](docs/DESIGN.md) · [docs/EVALS.md](docs/EVALS.md) ·
[docs/INTERVIEW.md](docs/INTERVIEW.md), the hard questions
