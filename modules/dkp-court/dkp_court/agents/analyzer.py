# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.agents.analyzer — deterministic intake analysis (ТЗ §8).

The user describes the problem in ordinary human language (Hebrew,
Russian or English).  The analyzer — deterministic, offline, reproducible —
extracts: preliminary dispute category, legally significant facts,
contradictions, missing information, clarifying questions, possible
claims with legal bases, procedural constraints.

This is a rule-based classifier over explicit multilingual keyword sets:
NOT a language model.  It never fabricates facts; anything it does not
recognise becomes a clarifying question.  An optional LLM provider may
re-phrase its output only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from ..court.strategy import Strategy, default_strategy_set
from ..jurisdictions.israel.provider import IsraelProvider

# category -> keywords in HE / RU / EN
CATEGORY_KEYWORDS: Dict[str, List[str]] = {
    "unpaid_services": [
        # HE
        "לא שילם", "לא שילמתי", "חשבונית", "עבדתי", "שירות", "לא קיבלתי תשלום",
        "חוב", "החזר כספי",
        # RU
        "не заплатил", "не оплатил", "не заплатили", "счет", "счёт", "услуг",
        "работал", "долг", "деньги не вернул", "не вернул деньги", "аванс",
        # EN
        "did not pay", "didn't pay", "unpaid", "invoice", "debt", "owed",
        "refund my money", "never paid",
    ],
    "refund_defective_goods": [
        "מוצר פגום", "לא עובד", "מקולקל", "פגם", "החזר מוצר", "ביטול עסקה",
        "брак", "не работает", "сломан", "дефект", "вернуть товар",
        "некачествен", "отменить сделку",
        "defective", "broken", "faulty", "return the product", "cancel the transaction",
        "does not work", "doesn't work",
    ],
    "property_damage": [
        "נזק", "שרט", "הרס", "נשבר", "דרדר",
        "повредил", "сломал", "царап", "разбил", "испортил", "ущерб",
        "damaged", "broke", "scratched", "ruined", "damage to my",
    ],
    "tenancy_deposit": [
        "שכירות", "פיקדון", "משכיר", "דירה", "שוכר", "ביטחונות",
        "аренд", "депозит", "квартир", "гарантийный платеж", "залог",
        "rent", "deposit", "landlord", "tenant", "lease",
    ],
    "unjust_enrichment": [
        "התעשר", "בלי תמורה", "בלי זכות",
        "обогатил", "без встречного", "неосновательное обогащение",
        "enriched", "at my expense", "without consideration",
    ],
}

AMOUNT_RE = [
    # 3,500 ש"ח / 3500 шекелей / 3500 shekels / 3500₪ / 3500 ILS
    re.compile(r"([\d,]+(?:\.\d{1,2})?)\s*(?:ש\"ח|שקל|₪|shekel|ILS|шекел)", re.I),
    re.compile(r"(?:שקלים|shekels|ILS|шекелей)\s*([\d,]+(?:\.\d{1,2})?)", re.I),
]

DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")

CLARIFYING_TEMPLATES = {
    "unpaid_services": [
        "What exactly was agreed (service, scope, price)?",
        "When did the work/service take place?",
        "What proof of the agreement exists (messages, contract, witnesses)?",
        "Was any payment made at all?",
    ],
    "refund_defective_goods": [
        "What was purchased, when and from whom (business/private seller)?",
        "What exactly is the defect?",
        "When and how did you notify the seller?",
        "Do you have the receipt and photos of the defect?",
    ],
    "property_damage": [
        "What exactly was damaged, and what is the repair estimate?",
        "How did the damage happen (who, when, how)?",
        "Is there documentation (photos, repair bills, witnesses)?",
    ],
    "tenancy_deposit": [
        "What does the lease say about the deposit?",
        "When was the lease terminated and the property returned?",
        "Did the landlord itemise deductions?",
    ],
    "unjust_enrichment": [
        "What exactly did the other side receive?",
        "Why do you say there was no legal basis for it?",
    ],
}


@dataclass
class IntakeAnalysis:
    category: str
    category_confidence: str            # classified | needs_clarification
    facts: List[str]
    amounts_found: List[float]
    dates_found: List[str]
    contradictions: List[str]
    missing_info: List[str]
    clarifying_questions: List[str]
    possible_claims: List[dict]
    procedural_constraints: List[dict]
    strategies: List[Strategy] = field(default_factory=list)
    language: str = "unknown"

    def as_dict(self) -> dict:
        return {
            "category": self.category,
            "category_confidence": self.category_confidence,
            "facts": self.facts,
            "amounts_found": self.amounts_found,
            "dates_found": self.dates_found,
            "contradictions": self.contradictions,
            "missing_info": self.missing_info,
            "clarifying_questions": self.clarifying_questions,
            "possible_claims": self.possible_claims,
            "procedural_constraints": self.procedural_constraints,
            "strategies": [s.as_dict() for s in self.strategies],
            "language": self.language,
        }


def detect_language(text: str) -> str:
    if not text:
        return "unknown"
    he = len(re.findall(r"[\u0590-\u05FF]", text))
    ru = len(re.findall(r"[\u0400-\u04FF]", text))
    en = len(re.findall(r"[A-Za-z]", text))
    if he >= ru and he >= en and he > 0:
        return "he"
    if ru > 0 and ru >= en:
        return "ru"
    if en > 0:
        return "en"
    return "unknown"


def extract_amounts(text: str) -> List[float]:
    out = []
    for pat in AMOUNT_RE:
        for m in pat.finditer(text or ""):
            try:
                out.append(float(m.group(1).replace(",", "")))
            except ValueError:
                continue
    return sorted(set(out))


def extract_dates(text: str) -> List[str]:
    return [m.group(0) for m in DATE_RE.finditer(text or "")]


def classify(text: str) -> Tuple[str, str]:
    """Best category by keyword hits (deterministic: max hits, ties by key)."""
    low = (text or "").lower()
    scores = {}
    for cat, kws in CATEGORY_KEYWORDS.items():
        score = sum(1 for k in kws if k.lower() in low)
        if score:
            scores[cat] = score
    if not scores:
        return "needs_clarification", "needs_clarification"
    best = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[0]
    return best[0], "classified" if best[1] >= 2 else "needs_clarification"


def analyze_intake(text: str,
                   provider: Optional[IsraelProvider] = None) -> IntakeAnalysis:
    prov = provider or IsraelProvider()
    language = detect_language(text)
    category, confidence = classify(text)
    amounts = extract_amounts(text)
    dates = extract_dates(text)
    facts = _split_facts(text)
    contradictions = _find_contradictions(facts)

    missing: List[str] = []
    questions: List[str] = []
    if category != "needs_clarification":
        questions = list(CLARIFYING_TEMPLATES.get(category, []))
        for q in questions:
            missing.append(q)
    else:
        questions = [
            "Please describe: what happened, when, with whom, and what do "
            "you want to happen now?",
            "What documents do you have?",
        ]
        missing.append("dispute category undetermined")
    if not amounts:
        questions.append("What is the exact amount in dispute (ILS)?")
    if not dates:
        questions.append("When did the events take place (dates)?")

    claims: List[dict] = []
    if category != "needs_clarification":
        for coa in prov.causes_of_action():
            if _coa_matches_category(coa.action_id, category):
                claims.append({
                    "action_id": coa.action_id,
                    "name": coa.name,
                    "elements": coa.elements,
                    "typical_remedies": coa.typical_remedies,
                    "amount": max(amounts) if amounts else None,
                })

    constraints = _procedural_constraints(amounts, prov)

    amount = max(amounts) if amounts else 0.0
    proven = _proven_ratio_estimate(facts, contradictions)
    strength = _evidence_strength_estimate(text)
    strategies = default_strategy_set(amount, proven, strength)

    return IntakeAnalysis(
        category=category, category_confidence=confidence,
        facts=facts, amounts_found=amounts, dates_found=dates,
        contradictions=contradictions,
        missing_info=sorted(set(missing)), clarifying_questions=questions,
        possible_claims=claims, procedural_constraints=constraints,
        strategies=strategies, language=language)


def _coa_matches_category(action_id: str, category: str) -> bool:
    mapping = {
        "unpaid_services": {"unpaid_services"},
        "refund_defective_goods": {"refund_defective_goods"},
        "property_damage": {"property_damage"},
        "tenancy_deposit": {"unpaid_services", "unjust_enrichment"},
        "unjust_enrichment": {"unjust_enrichment"},
    }
    return action_id in mapping.get(category, set())


def _procedural_constraints(amounts: List[float],
                            prov: IsraelProvider) -> List[dict]:
    out = []
    if amounts:
        amount = max(amounts)
        limit = prov.small_claims_limit_on("2026-12-03")
        out.append({
            "kind": "monetary_limit",
            "limit": limit,
            "amount": amount,
            "within": amount <= (limit or 0),
            "basis": "IL Courts Law 5744-1984 s.60; order of 2025-12-22 sets "
                     "39,900 ILS (verification levels recorded per entry)",
            "consequence": "above the limit: ordinary Magistrates Court "
                          "track (s.61) or waive the excess",
        })
    out.append({
        "kind": "claimant_kind",
        "within": "only individuals (יחיד) may use the small claims forum",
        "basis": "IL Courts Law s.60(a)",
    })
    out.append({
        "kind": "representation",
        "within": "attorney representation only with court leave (s.63)",
        "basis": "IL Courts Law s.63",
    })
    out.append({
        "kind": "limitation",
        "within": "7 years from accrual (non-land claims)",
        "basis": "Limitation Law 5718-1958 s.5(1)",
    })
    out.append({
        "kind": "yearly_claims",
        "within": "the court may refuse claims by a plaintiff who already "
                  "filed more than five claims that year in that court",
        "basis": "IL Courts Law s.60(b)",
    })
    return out


def _split_facts(text: str) -> List[str]:
    parts = re.split(r"(?<=[.!?;])\s+|\n+", (text or "").strip())
    return [p.strip() for p in parts if p and len(p.strip()) > 3]


def _find_contradictions(facts: List[str]) -> List[str]:
    """Naive contradiction detection: negated duplicates (he said X / not X)."""
    neg_markers = ("not ", "no ", "didn't", "did not", "לא ", "не ", "нет ")
    out = []
    for i, a in enumerate(facts):
        for b in facts[i + 1:]:
            a_low, b_low = a.lower(), b.lower()
            for nm in neg_markers:
                if a_low.replace(nm, "").strip()[:40] == b_low.replace(nm, "").strip()[:40] \
                        and (nm in a_low) != (nm in b_low):
                    out.append(f"'{a}' vs '{b}'")
    return out


def _proven_ratio_estimate(facts: List[str], contradictions: List[str]) -> float:
    """Explicit, documented heuristic for the strategy generator: statements
    minus contradictions over statements; never presented as a probability
    of a real court outcome."""
    if not facts:
        return 0.3
    base = 0.4 + 0.4 * (len(facts) / max(1, len(facts)))
    ratio = base - 0.15 * len(contradictions)
    return round(max(0.1, min(0.95, ratio)), 2)


def _evidence_strength_estimate(text: str) -> float:
    """Documented keyword heuristic for the strategy generator."""
    low = (text or "").lower()
    score = 0.3
    for kw in ("receipt", "invoice", "contract", "photo", "message", "whatsapp",
               "witness", "חשבונית", "חוזה", "תמונה", "עד", "чек", "договор",
               "фото", "свидетель", "сообщение"):
        if kw in low:
            score += 0.1
    return round(min(1.0, score), 2)
