# Two blind reads of each candidate (block-only)

After the candidates' response.md files are written and unpacked (step 7 of the
round), and before the push:

1. Start two separate workers. Each reads only one candidate's response.md, the
   cases its prompt showed, and (for novelty) the entries in bench/archive/. Neither
   sees the other's answer, the scores, or which candidate wrote what.
2. Each answers, per candidate:
   - `SPECIAL` if the change recognises particular cases (names, literal text,
     counts, positions) instead of judging code by a rule that would hold on code it
     has never seen; otherwise `GENERAL`;
   - `NOVEL` if the change tries an idea none of the archive entries tried; otherwise
     `REPEAT`.
3. Write `candidates/reads.json`:
   `{"cand_0": {"special": ["GENERAL", "SPECIAL"], "novel": ["NOVEL", "NOVEL"]}, ...}`
   and commit it with the candidates.

The judge (bench/judge.py) rejects a candidate only when both reads say SPECIAL; the
reads can never make a candidate pass. Novelty is recorded in the archive and doesn't
gate anything. Because these reads are Claude reading Claude's candidates, they share
its blind spots; the string-literal guard (special_cased) and the neutral case names
are the checks that don't depend on any model.
