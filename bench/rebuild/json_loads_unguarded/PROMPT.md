# Build: a static check for JSON parsing that can crash on bad input

Write one Python module (standard library only; use `ast`) with this function:

    def scan_file(path: str) -> list[int]:
        """Return the line numbers this check reports in the file."""

It reads the file as text and parses it. It must never import, execute or evaluate
the scanned code. A file that can not be read or parsed returns [].

## What to report

`json.loads(...)` (also `from json import loads`) that is not inside a `try` whose
handlers catch `json.JSONDecodeError`, `ValueError`, `Exception` or everything.
Report the line of the call. Model and API responses often return malformed JSON,
and an unguarded parse crashes.

## What not to report

- A guarded call (inside such a `try`).
- Calls inside test functions (name starts with `test`): a test should crash on
  bad JSON.
- Parsing data the program wrote itself: the text comes from reading a file whose
  name is a `.json` string literal in the same function (a manifest, a cache, a
  results file), e.g. `json.loads(Path("out/manifest.json").read_text())` or a
  path built from such a literal.
- Parsing a command's stdout after the function has checked that command's exit
  code (`returncode`), since a failed run is already handled.
- `json.load(fh)` is out of scope for this check (only `loads`).

## Deliverable

- The module, and a few small tests of your own (hand-written snippets: at least
  3 that must be reported and 3 that must not), run with pytest, passing.
- Keep it under about 250 lines. Precision matters: a false alarm on ordinary code
  costs as much as a miss.

