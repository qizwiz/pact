# Labelled cases for `X.choices[0]` guard checks

Each `.case` file is one function, alone, copied from an open-source project and then
rewritten by an operator whose label is known in advance (cases are stored as `.case`,
not `.py`, so linters, pytest and pact's own self-scan leave them alone):

| family | what changed | label |
|---|---|---|
| original | nothing (every `choices[0]` read was judged guarded by hand) | SAFE |
| perturb-in-eq | guard rewritten to an equivalent form an e-graph rule covers | SAFE |
| perturb-out-eq | guard rewritten to an equivalent form no hand rule covers (`0 < len(x)`, `x != []`, ...) | SAFE |
| perturb-alpha | receiver variable renamed | SAFE |
| thrash | a no-op line at the top of every block | SAFE |
| perturb-wild | guard replaced by a form found in other people's code on GitHub that implies non-empty (`len(x) == 1`, `len(x) > 1`, `len(x) == 2`) | SAFE |
| mutate | guard deleted, inverted, weakened to `len(x) >= 0` / `> -1`, or reduced to `is not None` | BUG |

Seeds: 7 functions from camel-ai/camel at 09d0ffaf6d2091247a41d497e79fc21c6eb15ea6
(Apache-2.0) and 8 from agno-agi/agno at 2b8fadef9a9b1c37118c56b9023fd11c9d02e882
(MPL-2.0). The copied code stays under its project's license; the `seed` field in
`manifest.json` names the file and function each case came from.

`triage_*.tsv`: every non-test `choices[0]` read in camel (09d0ffa), agno (2b8fade) and
mem0ai/mem0 (01e71093f862b7a76d83384433f7be3a955da06e), judged by reading the code before
any tool ran on agno and mem0. 39 sites are real unguarded reads (8 camel, 8 agno, 23 mem0).

Score any checker: `python bench/llm_choices/score.py` (cases), or with local clones
`python bench/llm_choices/score.py --repos CAMEL AGNO MEM0`.
