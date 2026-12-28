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

## Tuning without fooling yourself

The 40 cases are split into 20 `dev` and 20 `test`. Failures on `dev` were read one by one, and the
prompt and tools were changed because of them. `test` was used only to measure. Improving on cases you
have read proves little; the `test` column is the one to quote.

Both versions see the same tickets, so they are compared case by case with McNemar's exact test
([`compare.py`](../evals/compare.py)).

## Inventions

Counted by rule, in every reply: an amount or reference that appears nowhere in what the model was
given, and a claim such as "we have refunded" when the database says otherwise. Invented policy in plain
words is not caught, so the number is a lower bound.

## Limitations

- 20 test cases give wide intervals. One case is 5 percentage points.
- The person who wrote the cases also wrote the prompt.
- One ticket and one reply. Real customers answer back.
- Results are for one small model. A stronger model would start higher and gain less.
