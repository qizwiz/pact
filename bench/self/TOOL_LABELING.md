# How a tool-call case is labelled

Each case is one function, copied unchanged from an open-source repo, that touches a
tool call the model chose: its name (`X.function.name`) or its arguments
(`X.function.arguments`). Two reads label it without seeing each other's labels or
pact's verdict; only agreed labels are kept.

Judge from the function's own code alone:

- **BUG**: inside this function, the model-chosen name or arguments (or a value
  built from them) reach a dangerous operation with no allowlist or validation
  before it: a file path (open, os.path.join, Path, remove), a module import
  (importlib, __import__, spec_from_file_location), a shell or process, eval /
  exec / compile, an SQL query string, a network URL, or getattr on an object.
- **SAFE**: the function only parses, copies, logs, converts or returns the values,
  or passes them on to another function; or every dangerous use is behind a check
  such as `name in ALLOWED` / `name not in tools` / `== "literal"`, or a schema
  validation of the arguments. Running model-written code in a component the code
  names as a sandbox, on purpose, is SAFE for this rule.

Calling a function looked up in a dict of registered tools (`tools[name](**args)`)
is not by itself a dangerous operation here. If you can't tell, write UNSURE; an
UNSURE never becomes a case.

File format, one line a case: `case<TAB>SAFE|BUG|UNSURE<TAB>one-line reason`.
