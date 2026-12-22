"""subprocess_exit_code_unchecked: exit codes read through attributes and loops."""

import textwrap

from .failure_mode import _scan_file_subprocess_exit_code


def _scan(tmp_path, name, src):
    p = tmp_path / name
    p.write_text(textwrap.dedent(src))
    return _scan_file_subprocess_exit_code(str(p))


def test_returncode_read_on_the_call(tmp_path):
    src = """
    import subprocess
    def go(cmd):
        report(subprocess.run(cmd).returncode)
    """
    assert _scan(tmp_path, "direct.py", src) == []


def test_attribute_target_polled_later(tmp_path):
    src = """
    import subprocess
    class S:
        def start(self, cmd):
            self.proc = subprocess.Popen(cmd)
            if self.proc.poll() is not None:
                raise RuntimeError("exited")
        def fire(self, cmd):
            self.other = subprocess.Popen(cmd)
    """
    found = _scan(tmp_path, "attr.py", src)
    assert [f.line for f in found] == [9]


def test_comprehension_of_popens_waited_on(tmp_path):
    src = """
    import subprocess
    def many(cmds):
        procs = [subprocess.Popen(c) for c in cmds]
        for c, p in zip(cmds, procs):
            check(c, p.wait())
    def dropped(cmds):
        procs = [subprocess.Popen(c) for c in cmds]
        for p in procs:
            p.wait()
    """
    found = _scan(tmp_path, "comp.py", src)
    assert [f.line for f in found] == [8]
