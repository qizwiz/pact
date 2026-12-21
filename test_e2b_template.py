"""sandbox.py uses the pact-sandbox template and falls back to the base image; no network."""

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sb = _load("sandbox")
tpl = _load("e2b_template")


class _Result:
    def __init__(self, exit_code=0):
        self.exit_code, self.stdout, self.stderr = exit_code, "1 passed", ""


class _Box:
    def __init__(self, log):
        self.log = log

    def update_network(self, opts):
        self.log.append(("network", opts["allow_internet_access"]))

    @property
    def commands(self):
        return self

    @property
    def files(self):
        return self

    def run(self, cmd, timeout=None):
        self.log.append(("run", cmd.split()[0:3]))
        return _Result()

    def write(self, path, text):
        self.log.append(("write", path))

    def kill(self):
        self.log.append(("kill",))
        return True


def _fake(log, template_ok):
    class Sandbox:
        @staticmethod
        def create(template=None, timeout=None):
            log.append(("create", template))
            if template is not None and not template_ok:
                raise RuntimeError("template not found")
            return _Box(log)

    return Sandbox


def test_uses_template_without_installing(monkeypatch):
    log = []
    monkeypatch.setattr(sb, "_sandbox_cls", lambda: _fake(log, True))
    r = sb.run_pytest("def test_x(): pass\n")
    assert r.template == "pact-sandbox" and r.exit_code == 0
    assert ("create", "pact-sandbox") in log
    assert not any(e[0] == "run" and e[1][:2] == ["pip", "install"] for e in log)
    assert log.index(("network", False)) < log.index(
        ("write", "/home/user/test_finding.py")
    )
    assert log[-1] == ("kill",)


def test_falls_back_to_base_image(monkeypatch):
    log = []
    monkeypatch.setattr(sb, "_sandbox_cls", lambda: _fake(log, False))
    r = sb.run_pytest("def test_x(): pass\n")
    assert r.template == "base"
    pip = log.index(("run", ["pip", "install", "-q"]))
    assert pip < log.index(("network", False))
    assert log[-1] == ("kill",)


def test_template_installs_pytest_and_pact():
    assert tpl.NAME == "pact-sandbox"
    assert "pytest" in tpl.PACKAGES
    assert any(p.startswith("git+https://github.com/qizwiz/pact") for p in tpl.PACKAGES)
