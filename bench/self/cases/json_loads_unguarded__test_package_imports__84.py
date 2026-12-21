def _sheaf(tmp_path):
    import json

    proj = tmp_path / "proj"
    proj.mkdir()
    out = _run_isolated(_SHEAF_PROBE.format(pkg=_PKG, root=str(proj)), tmp_path)
    return json.loads(out.strip().splitlines()[-1])
