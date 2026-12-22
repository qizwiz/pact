# Build: a static check for subprocess failures that go unnoticed

Write one Python module (standard library only; use `ast`) with this function:

    def scan_file(path: str) -> list[int]:
        """Return the line numbers this check reports in the file."""

It reads the file as text and parses it. It must never import, execute or evaluate
the scanned code. A file that can not be read or parsed returns [].

## What to report

A call to `subprocess.run`, `subprocess.call` or `subprocess.Popen` (also when
imported as `from subprocess import run`) whose failure nobody would notice:
- it does not pass `check=True`, and
- its exit code is never looked at afterwards in the same function.
Report the line of the call.

## What not to report

- `check=True`, or `check=` with any non-constant value (the caller decides).
- The result is assigned and later its `.returncode` is read, or its
  `.stdout`/`.stderr` (or a name derived from them) is tested in an `if`, `while`,
  `assert` or conditional expression: the caller decides from the outcome. Many
  tools report results through a non-zero exit, so reading the output counts.
- The result is dropped but the function then checks that an output file the
  command writes exists (`.exists()`): success is read from the file.
- `subprocess.check_call` / `check_output` (they raise on failure).
- Calls inside test functions (name starts with `test`).
- A call whose first line carries a `# noqa` comment: the developer has marked it
  deliberate.
- Only returning `proc.stdout` without testing it does NOT count as handling it.

## Deliverable

- The module, and a few small tests of your own (hand-written snippets: at least
  3 that must be reported and 3 that must not), run with pytest, passing.
- Keep it under about 250 lines. Precision matters: a false alarm on ordinary code
  costs as much as a miss.

