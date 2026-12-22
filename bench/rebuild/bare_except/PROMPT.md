# Build: a static check for exceptions swallowed silently

Write one Python module (standard library only; use `ast`) with this function:

    def scan_file(path: str) -> list[int]:
        """Return the line numbers this check reports in the file."""

It reads the file as text and parses it. It must never import, execute or evaluate
the scanned code. A file that can not be read or parsed returns [].

## What to report

An exception handler that hides every error and does nothing about it:
- a bare `except:`, or `except Exception:` / `except BaseException:`
- whose body does nothing with the error: only `pass`, `...`, or `continue`.
Report the line of the `except`.

## What not to report

- A handler that logs, re-raises, returns or assigns a fallback, records the error
  or does any other real work: it handles the error.
- A narrow handler (`except KeyError:`, `except (OSError, ValueError):`).
- Handlers inside test functions (a function whose name starts with `test`):
  a test that swallows errors on purpose is the test's business.
- A handler whose `except` line carries a `# noqa` or `# pragma: no cover` comment
  (any code after it, e.g. `# noqa: S110`): the developer has marked it deliberate.

## Deliverable

- The module, and a few small tests of your own (hand-written snippets: at least
  3 that must be reported and 3 that must not), run with pytest, passing.
- Keep it under about 250 lines. Precision matters: a false alarm on ordinary code
  costs as much as a miss.

