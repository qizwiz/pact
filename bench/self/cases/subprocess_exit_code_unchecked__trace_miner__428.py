def mine_invariants(
    root: Path,
    test_cmd: Optional[str] = None,
    timeout: int = 30,
) -> list[MinedInvariant]:
    """
    Run the project's test suite under a sys.settrace tracer, collect
    function entry/exit observations, then check invariant templates.

    Returns a list of MinedInvariant where confidence == 1.0 and call_count >= 3.

    Parameters
    ----------
    root:
        Project root directory.
    test_cmd:
        Optional explicit test command (list or shell string). If None,
        tries to detect pytest in .venv or falls back to 'pytest'.
    timeout:
        Subprocess timeout in seconds.
    """
    root = Path(root).resolve()

    # Resolve Python executable
    python_exe = _find_python(root)

    # Build pytest args — strip the executable from test_cmd if given
    pytest_args = _pytest_args_from_cmd(test_cmd, root)

    with tempfile.TemporaryDirectory() as tmpdir:
        runner_path = Path(tmpdir) / "_trace_runner.py"
        obs_path = Path(tmpdir) / "obs.pkl"
        runner_path.write_text(_TRACER_SOURCE, encoding="utf-8")

        env = {**_base_env(), "TRACE_MINER_OUT": str(obs_path)}

        subprocess.run(
            [python_exe, str(runner_path)] + pytest_args,
            cwd=str(root),
            env=env,
            timeout=timeout,
            capture_output=True,
            check=False,
        )

        if not obs_path.exists():
            # Tests may have failed but observations might still be written;
            # if not, return empty.
            return []

        with open(obs_path, "rb") as fh:
            raw_observations: dict[str, list[Observation]] = pickle.load(fh)

    # Filter to only observations from files under root
    filtered = _filter_to_project(raw_observations, root)

    # Evaluate templates
    invariants: list[MinedInvariant] = []
    for func_name, obs_list in filtered.items():
        invariants.extend(_eval_templates_for_observations(obs_list))

    return invariants
