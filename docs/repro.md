# Failing tests for `choices[0]` findings (repro.py)

`python -m pact.repro SOURCE.py FUNCTION --out test_x.py` writes a pytest file that
holds the flagged function as found, a stand-in (`Auto`) for everything it touches,
and one test: call the function with every LLM response's `choices` empty, once with
all comparisons false and once with all true. It fails while the function can hit
IndexError at `choices[0]` and passes once the read is guarded. Writing the test only
reads the source.

Running it (or `--confirm`, or `--bench DIR`) executes code copied from the scanned
repository. Do that only in the customer's own test environment, on their code,
during an engagement. pact's nightly job never runs code from a scanned repo.
