# Rebuilding the tool-call check from its prompt (Dec 21, 2026)

PROMPT.md describes llm_tool_call_unvalidated in words only. Four workers that never
saw pact's code each built the check from it (rebuild_N.py.txt, kept as text so
pytest and lint skip them). compare.py.txt runs pact's check and the four rebuilds.

- On the 128 labelled tool-call cases in bench/self: pact 127, rebuilds 127, 128, 128, 128.
- On agno, camel and mem0 (124 files that touch tool calls, never scanned before):
  all five agree except on 3 functions that only pact flags.
- Two blind reads of TOOL_LABELING.md called all 3 SAFE (getattr with a literal
  attribute name on a non-model value), so they joined bench/self as QUIET cases
  with origin "rebuild-disagreement".

Where rebuilds disagree, the prompt or one rebuild is wrong; labelled, the
disagreement becomes a case, so new cases no longer depend on new repos only.
