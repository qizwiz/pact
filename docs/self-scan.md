# pact on pact (Dec 20, 2026)

`python bench/self_scan.py OUT` runs every pact check on pact itself, anti-unifies the
findings of each check into templates, and records whether each finding's result is
read later in its function. On Dec 20 that gave 37 findings from 3 of the 19 checks.
The other 16 found nothing; most target code pact doesn't contain (LLM response
reads, Django, Go, TypeScript).

Each group was then settled by reading the code around every member:

| check | group (template) | n | verdict |
|---|---|---|---|
| subprocess exit code unchecked | `subprocess.run(..., check=False)`, output read after | 9 | false alarm: the tools (CrossHair, pytest, TLC, git, a Hypothesis script) use a non-zero exit to report results, and each caller decides from the output, handling empty output |
| subprocess exit code unchecked | `subprocess.run(..., check=False)`, result dropped | 1 | false alarm: trace_miner reads success from the observations file the run writes |
| subprocess exit code unchecked | `subprocess.run(..., check=check)` | 1 | false alarm: the caller chooses; pact doesn't follow the variable |
| json.loads unguarded | parsing files pact itself wrote (manifests, ratchet, sites) or in tests | 23 | false alarm: the data is pact's own output, and a test should crash on bad JSON |
| json.loads unguarded | vrefactor `--rules` file, one JSON object a line | 1 | real but minor: a bad line in a user's rules file ends in a traceback, not a message |
| bare except | `except Exception: pass` | 2 | deliberate: probing calls expected to raise (constraint_graph) and a test |

So on its own code these three checks are almost all false alarms. Each false-alarm
group is a rule for when to stay quiet: an exit code that is a result rather than a
failure, JSON the program wrote itself, a flag passed as a variable.

## Joined with intent farming (Dec 21)

`self_scan.py prompts OUT` lays each group's members (whole function, and whether the
result is read afterwards) next to pact intent's farm for each module: docstrings,
TODO/NOTE comments, the tests that cover it, and its git history. Two reads answer
each prompt without seeing each other, and `self_scan.py verdicts OUT` keeps only
verdicts they agree on. On Dec 21, 10 of 12 groups settled, all INTENDED, citing the
intent they relied on (for example trace_miner's own comment that tests may fail but
still write observations). Two stayed open: the vrefactor rules file (both UNSURE:
nothing states how a bad line should be handled) and a Crosshair probing loop (one
INTENDED, one UNSURE). bench/self/ holds the settled members as labelled cases
(QUIET: the check should stay silent), the seed set for teaching these checks.

## A security check: llm_tool_call_unvalidated (Dec 21)

Flags a tool name or tool arguments chosen by the model that reach a file path, an
import, a shell, eval/exec, an SQL string, a network call or getattr with no
allowlist or validation first. On 117 real functions that handle tool calls, from 11
open-source agent repos, two blind reads agreed on every label and pact matched all
117. The one real finding is in openai/swarm's customer-service example: the model's
tool name is joined into a path under tools/ and that file is imported and run, so
a name like `../..` loads code from outside tools/. bench/self also holds 11 cases
by construction; the one pact still gets wrong (a model value used only as a query
parameter to a fixed URL) is left for the nightly loop.
