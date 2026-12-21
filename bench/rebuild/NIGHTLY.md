# The rebuild step of the nightly round

Runs in the Duet session after the real-code scan (step 4), before candidates are
written, so tonight's prompts see the new misses. CLONE is tonight's scanned repo
(/tmp/wild_repo) when the scan ran; otherwise skip the step.

1. `CHECK=$(python bench/rebuild/rebuild.py pick $NIGHT)`
2. Start four separate workers. Each reads only `bench/rebuild/$CHECK/PROMPT.md`,
   never pact's code, and writes `/tmp/rebuild/rebuild_<i>.py` plus its own tests.
3. `python bench/rebuild/rebuild.py compare $CHECK /tmp/rebuild candidates/rebuild $REPO /tmp/wild_repo`
   (exit 2: licence not MIT, Apache-2.0 or BSD; skip the rest).
4. Two separate workers label `candidates/rebuild/cases/` by the rule in PROMPT.md
   (and bench/self/TOOL_LABELING.md for the tool-call check), each into
   `candidates/rebuild/triage_a.tsv` / `triage_b.tsv`, never seeing the other's file,
   sites.json or any version's verdict.
5. `python bench/rebuild/rebuild.py merge candidates/rebuild`, then
   `python bench/rebuild/rebuild.py add candidates/rebuild bench/self` so the
   prompts see the new cases. Step 8 of the round resets bench/; GitHub's job adds
   the cases again from candidates/rebuild.

A failed rebuild step isn't a failed round: skip it and carry on.
Nothing from the clone is imported or run; it is read as data only.
