def test_to_json_is_valid(self):
        r = self._make_result(["verified"])
        data = json.loads(r.to_json())
        assert "results" in data
        assert data["results"][0]["status"] == "verified"
