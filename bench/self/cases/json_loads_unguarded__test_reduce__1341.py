def test_json_output(self, tmp_path, capsys):
        import json
        from .cli import _metrics_cmd

        self._write(tmp_path, "core.py", "def f(): pass\n")
        self._write(tmp_path, "user.py", "import requests\nfrom core import f\n")
        rc = _metrics_cmd([str(tmp_path), "--json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert isinstance(data, list)
        assert all("module" in m and "distance" in m and "zone" in m for m in data)
