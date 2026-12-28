# Evals

## What a case is

[`cases.yaml`](../evals/cases.yaml) holds 40 tickets against a small fictional shop. Each names the
exact changes that must be in the database at the end. **Any missing or extra change fails the case**,
so refunding the right item and also crediting the order is a failure. The reply is checked with
patterns, only for facts it has to mention.

No model grades another model. The score is the same every time for the same run.

## Is the harness itself right?

A benchmark that cannot be passed, or cannot be failed, measures nothing. So the tests check it without
any model:

- A scripted solution passes all 40 cases.
- An agent that does nothing and replies politely passes none.
- With injected faults and retries turned off, the scripted solution fails cases it otherwise passes.

## Results

Qwen3.5-4B (4-bit), temperature 0, llama.cpp on GitHub's 4-core Arm machines, one trial per case.

| 20 held-out `test` cases | baseline | v2 | v3 |
|---|---|---|---|
| Solved | 10 (50%) | 12 (60%) | **16 (80%)** |
| 95% interval | 30–70% | 39–78% | 58–92% |
| Tickets with a wrong change to an order or money | 4 | 7 | **0** |
| Median / p95 seconds per ticket | 37 / 109 | 34 / 74 | 49 / 108 |
| Mean tokens per ticket | 5,072 | 5,995 | 10,181 |
| Tokens per solved ticket | 10,143 | 9,991 | 12,726 |
| Tool calls refused or failed, as the model saw it | 0 of 51 | 1 of 61 | 9 of 77 |

| | Gained | Lost | p-value |
|---|---|---|---|
| baseline → v2 | 4 | 2 | 0.69 |
| baseline → v3 | 6 | 0 | **0.03** |
| v2 → v3 | 6 | 2 | 0.29 |

On the 20 `dev` cases used for tuning: 8, 13 and 18.

- **v3 is better than the baseline.** 20 cases are too few to say more than that. The step from v2 to v3
  could be chance in the pass rate. The wrong changes, 7 against 0, are the stronger reason to prefer it.
- **It costs twice the tokens per ticket**, because of the extra calls and the longer prompt. All 9 refused calls in v3 are the
  server asking for the missing check.
- The seconds are for a small CPU machine. They compare the versions and say nothing about a GPU.

### Do retries help?

Three `test` cases contain five injected failures: calls that fail before they run, and a refund whose
reply is lost. v3 solves all three, with retries **and without**. Without them the model reads "try
again" and does.

Retries still pay. They used 29% fewer tokens on those tickets (39,586 against 55,753). They also gave
the customer a better answer: with the lost reply and no retry, the model's second attempt was refused,
and it told the customer that the mugs "were already refunded". There was one refund either way.

### What v3 still gets wrong

- *Change my email address*, *your courier was rude, I want compensation*: it refuses politely. It
  should have passed both to a colleague.
- *Return a hand blender after 30 days*: the right refusal with the wrong reason. Electronics have 10.
- *Return a clock after 54 days*: the right refusal, but it says the clock was a final sale. It was not.

## Tuning without fooling yourself

The 40 cases are split into 20 `dev` and 20 `test`. Failures on `dev` were read one by one, and the
prompt and tools were changed because of them. `test` was used only to measure. Improving
on cases you have read proves little; the `test` column is the one to quote.

`test` was run twice. After the first run I found that in one case the injected failure was used up by a
call the server had refused, so the reply was never lost. That was fixed in the harness, not the agent.
The second run gave the same verdicts and, word for word, the same replies.

Both versions see the same tickets, so they are compared case by case with McNemar's exact test
([`compare.py`](../evals/compare.py)).

## Inventions

Counted by rule, in every reply: an amount or reference that appears nowhere in what the model was
given, and a claim such as "we have refunded" when the database says otherwise. Invented policy in plain
words is not caught, so the number is a lower bound. On `test` it finds one in baseline and none in v3,
although v3's "final sale" above is one.

## Limitations

- 20 test cases give wide intervals. One case is 5 percentage points.
- The person who wrote the cases also wrote the prompt.
- One ticket and one reply. Real customers answer back.
- Results are for one small model. A stronger model would start higher and gain less.
