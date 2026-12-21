# How a real-code case is labelled

Each case is one function, copied unchanged from an open-source repo, that reads
`X.choices[0]` (an LLM response's first choice). Two reads label it, each without
seeing the other's labels or pact's verdict. Only labels both reads agree on are kept.

Judge from the function's own code alone:

- **BUG**: some `X.choices[0]` read can run when `X.choices` is empty. Treat
  parameters, API results, streamed chunks and anything built outside the function as
  possibly empty. A read inside `try` with `except IndexError` (or a broader except
  that handles it by returning or carrying on) is not a BUG. An except that only logs
  and raises again does not handle it.
- **SAFE**: on every path to every `X.choices[0]` read, the function's own code
  rules out an empty list: a length or truth test, an early return, a loop over the
  choices, a list it built itself with items, or an except that catches the failure.

A guard in another function (`if _no_choices(r): return`) counts only if its body is
in the case; otherwise the read is UNSURE.

Never label from what the library promises ("the API always returns one choice"):
that is the assumption the check exists to question. If you can't tell, write
UNSURE; an UNSURE never becomes a case.

File format, one line a case: `case<TAB>SAFE|BUG|UNSURE<TAB>one-line reason`.
