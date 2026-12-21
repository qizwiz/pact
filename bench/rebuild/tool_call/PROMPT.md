# Build: a static check for model-chosen tool calls that reach danger unvalidated

Write one Python module (standard library only; use `ast`) with this function:

    def scan_file(path: str) -> list[int]:
        """Return the line numbers of dangerous calls in this file that a
        model-chosen tool name or tool arguments reach without validation."""

It reads the file as text and parses it. It must never import, execute or evaluate
the scanned code. A file that can't be read or parsed returns [].

## What counts as model-chosen (the sources)

An LLM API response asks the program to call a tool. The model chooses:
- the tool's name: `X.function.name` (for any expression X, e.g. `tool_call.function.name`,
  `response.choices[0].message.tool_calls[0].function.name`), or the dict form
  `X["function"]["name"]`;
- the tool's arguments: `X.function.arguments`, or `X["function"]["arguments"]`.
Anything computed from those values inside the same function is model-chosen too:
assignments (`args = json.loads(tc.function.arguments)`), unpacking, loop variables
over them, `.items()`, subscripts (`args["path"]`), f-strings and string concatenation.

## What counts as dangerous (the sinks)

A model-chosen value (or one built from it) passed into:
- a file path: open, os.path.join, pathlib.Path, os.remove, os.unlink, shutil
  operations, os.makedirs and similar os / os.path / shutil functions that touch the
  filesystem;
- a module import: importlib.import_module, importlib.util.spec_from_file_location,
  __import__;
- a shell or process: os.system, os.popen, subprocess.* ;
- eval, exec, compile;
- an SQL query string: `.execute(...)` on a database cursor or connection (a receiver
  named like cursor, conn, connection, db, session, engine);
- a network URL: requests.* / httpx.* calls;
- getattr(obj, model_chosen_name) on an object.

## What makes it safe (validation)

The call is NOT reported when, before it in the same function, the model-chosen
value is checked:
- against an allowlist: `name in ALLOWED`, `name not in tools` (followed by an early
  return/raise/continue), `name == "literal"`;
- by a schema or pattern validator: `.model_validate(...)`, `.validate(...)`,
  `parse_obj`, `re.fullmatch` / `re.match` on it.
Calling a function looked up in a dict of registered tools (`tools[name](**args)`)
is not itself a dangerous sink. Only parsing, copying, logging, converting, returning
the values or passing them to another (non-sink) function is safe.

Work one function at a time: sources, propagation and validation are all judged
inside a single function body (nested functions are their own scope).

## Deliverable

- The module, and a few small tests of your own (hand-written snippets: at least
  3 that must be reported and 3 that must not), run with pytest, passing.
- Keep it under about 250 lines. Precision matters: a false alarm on ordinary agent
  code costs as much as a miss.
