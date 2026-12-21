def run_crosshair(
    fn_qualname: str, source_file: str, timeout: float = 10.0
) -> list[dict]:
    """Run Crosshair on *fn_qualname*, using cover mode for pure functions.

    - Pure functions (no I/O): ``crosshair cover`` — generates input corpus
      and detects exception-raising paths.
    - Impure functions: ``crosshair check`` — requires pre:/post: contracts;
      returns empty if none are present.

    Returns a list of violation dicts::

        {"file": str, "line": int, "message": str, "type": "crosshair_violation"}
        {"file": str, "line": int, "message": str, "type": "crosshair_cover",
         "inputs": [...], "raises": str}   # for exception-raising cover paths
    """
    pure = _is_pure_function(source_file, fn_qualname)

    # Derive module.qualname from file path for crosshair
    module = Path(source_file).stem
    # Try to find the package prefix
    parts = Path(source_file).parts
    try:
        pkg_idx = list(parts).index("pact-standalone") + 1
        pkg_parts = [p for p in parts[pkg_idx:] if p != "__pycache__"]
        module_path = ".".join(p.replace(".py", "") for p in pkg_parts)
        target = (
            f"{module_path}.{fn_qualname}"
            if "." not in module_path.split(".")[-1]
            else f"{module_path}"
        )
        target = f"{module_path}.{fn_qualname}"
    except (ValueError, IndexError):
        target = f"{module}.{fn_qualname}"

    if pure:
        cmd = [
            sys.executable,
            "-m",
            "crosshair",
            "cover",
            target,
            "--example_output_format",
            "pytest",
            "--per_condition_timeout",
            str(timeout),
            "--max_uninteresting_iterations",
            "10",
        ]
    else:
        cmd = [
            sys.executable,
            "-m",
            "crosshair",
            "check",
            target,
            "--per_condition_timeout",
            str(timeout),
        ]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout + 10,
            check=False,
        )
        raw = proc.stdout + proc.stderr
    except subprocess.TimeoutExpired:
        warnings.warn(
            f"crosshair timed out on {fn_qualname}", RuntimeWarning, stacklevel=2
        )
        return []
    except FileNotFoundError:
        warnings.warn(
            "crosshair not found — install with: pip install crosshair-tool",
            RuntimeWarning,
            stacklevel=2,
        )
        return []

    violations: list[dict] = []

    if pure:
        # Parse pytest-format cover output; execute each case to find raisers
        import importlib

        fn = None
        try:
            mod_name, attr = target.rsplit(".", 1)
            mod = importlib.import_module(mod_name)
            fn = getattr(mod, attr, None)
        except (ImportError, AttributeError):
            pass

        if fn is not None:
            # Extract assert lines: assert f(args) == value
            _assert_re = re.compile(r"assert \w+\((.+)\) == ")
            for line in raw.splitlines():
                m = _assert_re.match(line.strip())
                if not m:
                    continue
                args_src = m.group(1)
                try:
                    args = eval(f"({args_src},)", {})  # noqa: S307
                    fn(*args)
                except Exception as exc:
                    violations.append(
                        {
                            "file": source_file,
                            "line": 0,
                            "message": f"{type(exc).__name__}: {exc} — input: {args_src[:80]}",
                            "type": "crosshair_cover",
                        }
                    )
    else:
        # check mode: parse error lines
        err_re = re.compile(r"^(.+?):(\d+):\s*error:\s*(.+)$")
        for line in raw.splitlines():
            m = err_re.match(line.strip())
            if m:
                violations.append(
                    {
                        "file": m.group(1),
                        "line": int(m.group(2)),
                        "message": m.group(3),
                        "type": "crosshair_violation",
                    }
                )

    return violations
