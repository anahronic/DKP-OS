# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Semantic Evidence Engine tests (ТЗ-002 §7)."""
import pytest

from dkp_court.case.case_builder import Case, Party
from dkp_court.case.semantic import (MODALITIES, parse_case_assertions,
                                      parse_statement, validate_llm_extraction)


def parse(text, author="A"):
    return parse_statement("ST-1", text, author)


def first(text, author="A"):
    p = parse(text, author)
    assert p.assertions, f"no assertions parsed from: {text}"
    return p.assertions[0]


class TestPaymentSemantics:
    """The v0.1.0 non_payment bug: 'paid'/'payment' keywords proving
    NON-payment.  Now every case below is distinct."""

    def test_paid_he(self):
        a = first("הוא שילם לי 6000 שקלים")
        assert a.action == "payment" and a.negated is False
        assert a.modality == "factual"

    def test_not_paid_he(self):
        a = first("הוא לא שילם לי 6000 שקלים")
        assert a.negated is True and a.modality == "factual"

    def test_promise_he_is_not_payment(self):
        a = first("הוא התחייב לשלם לי 7000 שקלים")
        assert a.action == "payment"
        assert a.modality == "promise" and a.negated is False

    def test_partial_he(self):
        a = first("הוא שילם חלקית 3000 שקלים")
        assert a.partial is True and a.modality == "factual"

    def test_not_paid_ru(self):
        a = first("ответчик не оплатил работу на 5500 шекелей")
        assert a.action == "payment" and a.negated is True

    def test_promise_ru_is_not_payment(self):
        a = first("он обещал оплатить 5500 шекелей")
        assert a.modality == "promise" and a.negated is False

    def test_partial_ru(self):
        a = first("он частично оплатил 3000 шекелей")
        assert a.partial is True

    def test_not_paid_en(self):
        a = first("he did not pay me 6000 shekels")
        assert a.negated is True

    def test_never_paid_en(self):
        a = first("he never paid the invoice")
        assert a.negated is True

    def test_promise_en(self):
        a = first("he promised to pay 6000 shekels")
        assert a.modality == "promise" and a.negated is False

    def test_denial_of_debt(self):
        a = first("ответчик отрицает наличие задолженности")
        assert a.action == "debt_denial" and a.modality == "denial"

    def test_claimant_assertion_author(self):
        p = parse("он не оплатил 6000 шекелей", author="A")
        assert p.assertions[0].author == "A"


class TestNegationScope:
    def test_conditional_is_not_factual(self):
        a = first("если он не оплатит, я подам иск")
        assert a.modality == "conditional"

    def test_quoted_speech_is_reported(self):
        a = first("он сказал, что не оплатил")
        assert a.modality == "reported"

    def test_double_negation_embedded_clause(self):
        """'не отрицает, что не оплатил' = affirms the non-payment."""
        p = parse("он не отрицает, что не оплатил 6000 шекелей")
        pay = [a for a in p.assertions if a.action == "payment"]
        assert pay and pay[0].negated is True
        assert pay[0].modality == "factual"

    def test_no_marker_double_count(self):
        """'did not pay' must count ONE negation, not two (did not + not)."""
        a = first("he did not pay me")
        assert a.negated is True


class TestMultilingualCoverage:
    def test_signing_all_langs(self):
        for text in ("החוזה נחתם ב-2026-05-01",
                     "договор был заключен 2026-05-01",
                     "the contract was signed 2026-05-01"):
            p = parse(text)
            actions = [a.action for a in p.assertions]
            # ru yields both agreement (договор) and signing (был заключен)
            assert "signing" in actions or "agreement" in actions
            assert all(a.negated is False for a in p.assertions)

    def test_defect_all_langs(self):
        for text in ("המוצר מקולקל ולא עובד",
                     "товар бракованный и не работает",
                     "the product is defective and does not work"):
            a = first(text)
            assert a.action == "defect"

    def test_performance_all_langs(self):
        for text in ("ביצעתי את כל העבודה",
                     "я выполнил всю работу полностью",
                     "I performed the work fully"):
            a = first(text)
            assert a.action == "performance"

    def test_amounts_extracted(self):
        a = first("הוא לא שילם לי 6000 שקלים")
        assert a.amount is not None and float(a.amount) == 6000.0

    def test_first_person_subject(self):
        a = first("עבדתי שבועיים והוא לא שילם")
        assert a.subject == "A"   # first-person markers bind to the author


class TestCaseLevelParsing:
    def test_parse_case(self):
        c = Case(case_id="C", title="t")
        c.add_party(Party("A", "P"))
        c.add_party(Party("B", "D"))
        c.add_statement("החוזה נחתם, ביצעתי את העבודה", "A")
        c.add_statement("הנתבע לא שילם 6000 שקלים", "A")
        parses = parse_case_assertions(c)
        actions = [a.action for p in parses for a in p.assertions]
        assert "signing" in actions or "agreement" in actions
        assert "performance" in actions
        assert "payment" in actions


class TestLLMExtractionValidation:
    def test_valid_payload(self):
        out = validate_llm_extraction({
            "assertions": [{
                "statement_id": "ST-1", "subject": "B",
                "action": "payment", "negated": True,
                "modality": "factual", "partial": False,
                "quoted": False, "amount": 6000}]})
        assert out[0].negated is True

    def test_invalid_action_rejected(self):
        with pytest.raises(ValueError):
            validate_llm_extraction({"assertions": [{
                "statement_id": "ST-1", "subject": "B",
                "action": "bribery", "negated": True, "modality": "factual"}]})

    def test_invalid_modality_rejected(self):
        with pytest.raises(ValueError):
            validate_llm_extraction({"assertions": [{
                "statement_id": "ST-1", "subject": "B",
                "action": "payment", "negated": True, "modality": "certain"}]})

    def test_missing_field_rejected(self):
        with pytest.raises(ValueError):
            validate_llm_extraction({"assertions": [{
                "subject": "B", "action": "payment", "negated": True,
                "modality": "factual"}]})

    def test_no_payload_rejected(self):
        with pytest.raises(ValueError):
            validate_llm_extraction({"nothing": True})
