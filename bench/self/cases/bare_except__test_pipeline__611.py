def test_invalid_preencoded_falls_through_to_llm(self, monkeypatch):
        """Script without 'import z3' is treated as invalid — falls through to LLM."""
        from pact.contract_encoder import verify_contract

        called = []

        def fake_call_llm(prompt, model, key):
            called.append(True)
            raise RuntimeError("no key")

        monkeypatch.setattr("pact.contract_encoder._call_llm", fake_call_llm)
        try:
            verify_contract(
                contract="test",
                function_source="def f(): pass",
                function_name="f",
                api_key="fake",
                preencoded_z3_script="print('no z3 import here')",
            )
        except Exception:
            pass  # intentional — verifies oracle fallback
        assert called
