# Interview questions

Hard questions about this project, with short answers. Each one can be checked in the code.

## The result

**What did you measure?**
On 20 tickets never used for tuning, the final version solves 16 and the baseline 10 (p = 0.03). The
baseline wrongly changed an order or money on 4 of them, the final version on none.

**What surprised you?**
The better prompt made things worse in the way that matters. Version 2 solved 12 instead of 10, but took
wrong actions on 7 tickets instead of 4, because it was told to act. Asking for a check in the prompt was
not enough either: on 8 of 20 tickets version 3 tried to act without one, and the server refused.

**Is 16 of 20 good enough to ship?**
No. The 95% interval goes from 58% to 92%, the tickets are mine, and the model is small. I would let it
draft replies for a person first, and collect real failures.

**Did retries improve the score?**
No, and I expected them to. The model reads "try again" and does. Retries saved 29% of the tokens on the
tickets with failures and avoided one confusing reply.

**Does `check_policy` prove that the model used the right rule?**
No. It proves that the rule exists. A model can quote the towel rule for a toaster. It works because the
comparison is written down before the action, and the person who approves sees it.

## The idea

**What does it do, in two sentences?**
An agent answers support tickets for a fictional shop by calling tools on an MCP server. Reading is
free, changing an order follows rules in code, and refunds above ₹2,000 wait for a person.

**Why MCP and not plain function calls?**
The rules live in the server, so every client gets them: this agent, Claude Desktop, or one written
later. With plain functions inside the agent, a second client would have to copy the checks.

**Why no LangChain or similar?**
The loop is about 190 lines. The parts that matter here (stopping for a person, resuming, repeating a
call safely) are exactly the parts I would want to control, and a framework would hide them.

## Approval

**How do you stop the model from approving its own action?**
There is no tool for it. Approvals are decided through the command line, in a different process. The
model only ever sees `waiting_for_approval`.

**A person approves ₹3,299. Can the agent then refund something else?**
No. The approval holds a hash of the action: order, items, reason and the amount the server worked out.
Any difference gives another hash, and that needs a new decision. It also works only once and expires
after 24 hours.

**What happens to the process while a person decides?**
It ends. The run is a list of messages in the database. `resume` finds the tool call that has no answer
and makes it again. A crash is handled by the same code.

**Could the action run and the approval stay unused, or the other way round?**
No, both are written in one database transaction.

## Failures

**A refund worked but the reply was lost. Does a retry refund twice?**
No. The call carries an id made from the run and the call's position. The server saved the result under
that id in the same transaction as the refund, so the retry gets the saved result. The primary key on
`refunds` is the second line of defence, for clients that send no id.

**What if the same id arrives with other arguments?**
It is refused. The id is stored with a hash of the arguments.

**Which errors are retried?**
Only the ones marked `transient`, up to three attempts with growing, randomised waits. A wrong SKU or
broken JSON goes back to the model as a tool result, because repeating it cannot help.

**What if the model never finishes?**
After 12 model calls, an empty answer, or a model that stays unreachable, the ticket is escalated to a
person and the customer is told that someone will reply.

## Safety

**How do you handle prompt injection?**
I assume the prompt will fail and limit what a fooled model can do. The customer is fixed when the
server starts and is not a tool argument. Amounts come from the order. Large amounts need a person. A
fooled model can still make a small mistake on that customer's own orders, and the audit log shows it.

**Why does a stranger's order give the same error as one that does not exist?**
Otherwise the difference tells an attacker which order ids are real.

**What does the hash chain prove, and what does it not?**
It proves that no row in the middle was changed or removed. It does not detect the newest rows being cut
off, or a rewrite by someone who recomputes every hash. For that, the latest hash has to be stored
somewhere the attacker cannot write.

## Evals

**Why not let a model grade the answers?**
The outcome of a ticket is a change in a database, and that can be compared exactly. A grader model adds
cost, noise and its own mistakes. The price is that tone is not scored.

**How do you know the harness is right?**
A scripted solution passes all 40 cases, and an agent that does nothing passes none. Both are tests.

**Why split the cases?**
I read the failures on 20 `dev` cases and changed the prompt because of them, so a better score there is
expected. The other 20 were never used for tuning.

**Why McNemar's test?**
Both versions answer the same tickets. The cases both pass or both fail say nothing about which is
better, so the test looks only at the ones where they differ.

**Why BM25 and not embeddings?**
The policies are a few pages. BM25 needs no model, no index service and no network, and a miss can be
explained by looking at the words. With thousands of documents, or customers who use other words than
the policy does, I would add embeddings and measure whether they help.

## What I would do next

- Real tickets, with cases written by someone who did not write the prompt.
- Conversations with more than one turn.
- PostgreSQL in place of SQLite, because SQLite allows one writer at a time.
- Sign-in for the person who approves. The command line trusts whoever can open the database.
