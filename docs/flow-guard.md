# `llm_response_unguarded_flow`: judging guards by what they mean

## Scores

From `python bench/llm_choices/score.py --repos CAMEL AGNO MEM0`:

| checker | SAFE cases quiet | broken guards flagged | camel bugs | agno bugs | mem0 bugs | false alarms |
|---|---|---|---|---|---|---|
| `llm_response_unguarded` | 285/285 | 0/75 | 0 of 8 | 0 of 8 | 0 of 23 | 1 |
| `llm_response_unguarded_flow` | 285/285 | 75/75 | 8 of 8 | 8 of 8 | 23 of 23 | 0 |

The existing checker's quiet SAFE cases are silence: it reports nothing anywhere in these files.

## Why the existing checker misses them

- **Source.** A variable counts as an LLM response only when it is assigned from a call named `create`, `chat`, `invoke`, and so on. All 39 bugs read a parameter: `_parse_response(self, response)`.
- **Guard.** A read counts as guarded when the variable's name appears in any earlier `if` test. So `if x.choices is None:` and `if not x.choices: log(...)` (no exit) both count.
- **Proof.** `z3_engine._extract_llm_facts` rebuilds the scanner's facts, so `--verify` UNSAT means "the scanner found nothing", not "every path checks the list".

## What `flow_guard.py` does instead

- **Source.** Every `X.choices[0]` read counts. A name-resolved call graph was tried too. It missed a provider whose method name differs from the one the base class calls, and it added nothing for this field.
- **Guard.** Walk each function in order, carrying "X.choices is non-empty" facts from branch conditions on the current path: true tests, false tests before an early exit, `and`/`or` short-circuits, boolean aliases, and objects built with a non-empty list. A reassignment kills a fact.
- **Meaning.** "Non-empty" has exactly one counterexample, `[]`. So a condition that depends only on the list implies non-empty if and only if it is False on `[]` and True on some list. The condition is evaluated with only constants and whitelisted builtins. Anything else falls back to the hand-written rules.

How the guard side compares on the bench's perturbed guards:

| guard | unseen equivalent forms (`0 < len(x)`, `x != []`, ...) | forms from GitHub that imply non-empty (`len(x) == 1`, ...) |
|---|---|---|
| hand-written rules | 45/90 | 17/45 |
| rules learned from 63 fixes over an e-graph, plus enumerated equalities | 90/90 | 3/45 |
| evaluate on `[]` | 90/90 | 45/45 |

## How it was chosen

pact was split into source, guard and handler slots. A loop then did four things:
1. Scored the checker on labelled train items: camel's cases and triage. agno and mem0 were held out.
2. Blamed each wrong item on one slot.
3. Tried the alternatives for the most-blamed slot.
4. Admitted a change only if it was non-vacuous and discriminating, with its original quiet and some broken copy flagged on every seed, and found a real bug.

With a plain score the loop never left the starting checker. Widening the source adds false alarms before the guard can catch up, so silence scored best. Ranking non-vacuity first, the loop accepted three changes:
- the call-graph source
- the evaluate-on-`[]` guard
- try/except as "handled"

Held out, that reached 7 of 8 agno bugs and 23 of 23 mem0 bugs with no false alarms. Counting every `.choices` receiver, as shipped here, also catches the eighth.

## Limits

- **The guard was written after the GitHub forms were collected.** The idea is general and exact for conditions that depend only on the list, but it wasn't found blind.
- **One function at a time**, plus one level of "returns a response built with a non-empty list". No facts come from callers, so these limits cause false alarms, never missed reads.
- **OpenAI-style `choices` only.** Anthropic's `content[0]` and Gemini's `candidates` aren't covered yet. That's where a call graph earns its keep, because the field name doesn't announce a model response.
- **`test_flow_guard.py` checks the whole bench.** Any change that makes the checker quieter on a broken guard, or louder on a safe one, fails CI.

## Running branches against each other

`python bench/tournament.py BRANCH ... --base main [--repos CAMEL AGNO MEM0] --merge`
scores each branch's `flow_guard.py` on one fixed copy of the cases (so no branch can
win by editing them), keeps the branches that pass the gate against the base, ranks them,
then merges them in rank order onto a new local branch. Each merge is scored again and
undone if the combined result is worse. Nothing is pushed.

