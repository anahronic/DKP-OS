# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""LLM provider architecture tests (ТЗ-002 §14).

Includes a LIVE test of the real Z.ai chat provider (via the local `z-ai`
CLI transport) — skipped with an explicit reason when the CLI is not on
PATH; a mock is NEVER presented as a live test."""
import json
import shutil

import pytest

from dkp_court.agents.llm_provider import RuleBasedProvider
from dkp_court.agents.providers import (AnthropicProvider,
                                        OpenAICompatProvider,
                                        ProviderRegistry, ZAIChatProvider,
                                        extract_json_payload)


class TestJsonExtraction:
    def test_fenced(self):
        assert extract_json_payload(
            '```json\n{"ok": true}\n```') == {"ok": True}

    def test_plain(self):
        assert extract_json_payload('prefix {"a": 1} suffix') == {"a": 1}

    def test_garbage_rejected(self):
        with pytest.raises(ValueError):
            extract_json_payload("no json here at all")
        with pytest.raises(ValueError):
            extract_json_payload("[1,2,3]")   # not an object


class TestProviderRegistry:
    def test_per_role_selection(self):
        reg = ProviderRegistry()
        p = OpenAICompatProvider(base_url="http://localhost:9/v1",
                                 api_key="x", model="m")
        reg.set_role_provider("judge", p)
        assert reg.provider_for("judge") is p
        assert isinstance(reg.provider_for("lawyer_a"), RuleBasedProvider)

    def test_privacy_gate(self):
        """External providers are REFUSED without explicit consent."""
        reg = ProviderRegistry()
        external = OpenAICompatProvider(base_url="http://localhost:9/v1",
                                        api_key="x", model="m")
        reg.set_role_provider("lawyer_a", external)
        with pytest.raises(PermissionError):
            reg.complete("lawyer_a", "user-1", "sys", "case materials",
                         case_materials_included=True)
        reg.allow_external("user-1", True)
        import urllib.error
        with pytest.raises((RuntimeError, urllib.error.URLError)):
            # gate passed; the dead endpoint raises URLError/RuntimeError
            reg.complete("lawyer_a", "user-1", "sys", "data")

    def test_audit_log(self):
        reg = ProviderRegistry()
        reg.complete("lawyer_a", "u", "sys", "data")
        entry = reg.audit_log[-1]
        assert entry["role"] == "lawyer_a" and entry["user_id"] == "u"
        assert entry["provider"] == "rule-based"
        assert "data" not in json.dumps(entry)  # no payloads in the log

    def test_structured_proposal_validation(self):
        """Invalid schema values are REJECTED, not coerced (§14)."""
        from dkp_court.case.semantic import validate_llm_extraction

        class FakeProvider(RuleBasedProvider):
            name = "fake"
            payload = None

            def complete(self, system, user, **kw):
                return '```json\n' + json.dumps(self.payload) + '\n```'

        reg = ProviderRegistry()
        fake = FakeProvider()
        reg.set_role_provider("lawyer_a", fake)
        fake.payload = {"assertions": [{
            "statement_id": "ST-1", "subject": "B", "action": "payment",
            "negated": True, "modality": "factual"}]}
        out = reg.propose_structured(
            "lawyer_a", "u", "sys", "data", validate_llm_extraction)
        assert out.validated and out.payload["assertions"][0]["action"] == "payment"

        fake.payload = {"assertions": [{
            "statement_id": "ST-1", "subject": "B",
            "action": "bribery", "negated": True, "modality": "factual"}]}
        out2 = reg.propose_structured(
            "lawyer_a", "u", "sys", "data", validate_llm_extraction)
        assert not out2.validated and out2.errors

    def test_integration_status_honest(self):
        reg = ProviderRegistry()
        status = {p["provider"]: p for p in reg.integration_status()}
        assert status["zai-cli"]["live_tested"] is True
        assert status["anthropic"]["live_tested"] is False
        assert "NOT live-tested" in status["anthropic"]["note"]


class TestAnthropicRequestFormation:
    """Anthropic integration is documented; request formation is tested
    without a real key (no mock dressed as a live test)."""

    def test_missing_key_raises(self):
        p = AnthropicProvider(api_key="", model="claude-sonnet-4-5")
        with pytest.raises(RuntimeError):
            p.complete("sys", "user")

    def test_openai_compat_local_no_key(self):
        p = OpenAICompatProvider(base_url="http://localhost:11434/v1",
                                 api_key="", model="llama3")
        assert p._local is True


@pytest.mark.skipif(not shutil.which("z-ai"),
                    reason="PLATFORM: z-ai CLI (external Z.ai service) not "
                           "available in this environment")
class TestZaiLiveProvider:
    """LIVE integration test against the real Z.ai chat service through
    the local CLI transport (observed model: glm-4-plus)."""

    def test_live_completion(self):
        provider = ZAIChatProvider()
        out = provider.complete(
            "You answer with a single JSON object and nothing else.",
            'Return exactly {"ok": true, "lang": "he"}')
        payload = extract_json_payload(out)
        assert payload == {"ok": True, "lang": "he"}

    def test_live_structured_extraction(self):
        """Live LLM proposes semantic assertions; schema validation
        rejects garbage; the proposals never determine statement states."""
        from dkp_court.case.case_builder import Case, Party
        from dkp_court.case.semantic import validate_llm_extraction
        from dkp_court.agents.providers import propose_assertions
        reg = ProviderRegistry()
        reg.set_role_provider("lawyer_a", ZAIChatProvider())
        reg.allow_external("live-test-user", True)
        case = Case(case_id="LIVE", title="t")
        case.add_party(Party("A", "P"))
        case.add_party(Party("B", "D"))
        case.add_statement("הנתבע לא שילם 6000 שקלים עבור העבודה", "A")
        case.add_statement("הנתבע הבטיח לשלם אבל ההבטחה לא קוימה", "A")
        out = propose_assertions(reg, "lawyer_a", "live-test-user", case)
        assert out.provider == "zai-cli"
        # whatever the model returns must pass schema validation (or be
        # rejected as invalid — never silently coerced)
        if out.validated:
            assertions = out.payload.get("assertions", [])
            assert isinstance(assertions, list)
            actions = {a.get("action") for a in assertions
                        if isinstance(a, dict)}
            assert actions <= {"payment", "performance", "signing",
                               "agreement", "delivery", "defect", "notice",
                               "damage", "debt_denial", "enrichment",
                               "ownership", "other"}
            # the LLM proposed; statement states are NEVER set here (§7):
            for a in assertions:
                assert "state" not in a  # no determinations in proposals
