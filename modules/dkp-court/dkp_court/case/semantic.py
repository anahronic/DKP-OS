# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.case.semantic — Semantic Evidence Engine (ТЗ-002 §7).

Replaces keyword matching as the basis of legally significant facts.
A statement is parsed into structured assertions:

    subject · action · object · time · amount · negation · modality ·
    author · quoted · evidence links

Distinct meanings that keyword matching conflated (the v0.1.0 non_payment
bug: "paid"/"payment" matching as proof of NON-payment):

  respondent paid                  -> action=payment negated=False factual
  respondent did not pay            -> action=payment negated=True  factual
  respondent promised to pay        -> action=payment modality=promise (proof
                                       of an OBLIGATION, not of payment!)
  respondent partially paid         -> action=payment partial=True
  claimant asserts non-payment      -> author=A (party assertion)
  respondent denies the debt        -> action=debt_denial author=B

Rules (§7):
  * negation scope: a negation marker within the marker window BEFORE the
    action verb negates that verb; double negation flips back;
  * conditionals (if/אם/если) mark the assertion conditional — no factual
    assertion;
  * quoted/reported speech marks the assertion as reported: the AUTHOR
    asserts the speech, not the content (reliability limit);
  * promises/obligations never count as performance or non-performance;
  * an LLM may PROPOSE extractions (structured, schema-validated), but
    never assigns statement states — states remain deterministic (§7).
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# assertion model
# ---------------------------------------------------------------------------

ACTIONS = ("payment", "signing", "agreement", "performance", "delivery",
           "defect", "notice", "damage", "debt_denial", "enrichment",
           "ownership", "other")

MODALITIES = ("factual", "promise", "obligation", "denial", "conditional",
              "reported")


@dataclass(frozen=True)
class SemanticAssertion:
    assertion_id: str
    statement_id: str
    author: str                  # A | B | neutral — who asserts
    subject: str                 # A | B | other — who it is about
    action: str                  # ACTIONS
    negated: bool                # NOT applied to the action
    modality: str                # MODALITIES
    partial: bool = False
    quoted: bool = False         # reported speech
    amount: Optional[Decimal] = None
    time: Optional[str] = None
    language: str = "unknown"
    evidence_ids: Tuple[str, ...] = ()
    source_text: str = ""

    def matches(self, action: str, subject: Optional[str] = None,
                negated: Optional[bool] = None,
                modality: Optional[str] = None,
                author: Optional[str] = None,
                partial: Optional[bool] = None) -> bool:
        return (self.action == action
                and (subject is None or self.subject == subject)
                and (negated is None or self.negated == negated)
                and (modality is None or self.modality == modality)
                and (author is None or self.author == author)
                and (partial is None or self.partial == partial))


@dataclass
class SemanticParse:
    statement_id: str
    language: str
    assertions: List[SemanticAssertion] = field(default_factory=list)


# ---------------------------------------------------------------------------
# trilingual pattern engine
# ---------------------------------------------------------------------------

# action verb lemmas per language (imperative token windows: negation markers
# must appear within NEG_WINDOW tokens before the verb)
ACTION_PATTERNS = {
    "payment": {
        "he": [r"שילם|שילמה|שילמו|שילמתי|אשלם|תשלום|לשלם|שולם|לא שולם"],
        "ru": [r"оплатил|оплатила|оплатили|оплатить|оплатит|оплачена|оплачен|"
               r"заплатил|заплатила|заплатили|заплатить|заплатит|уплатил|уплатить|"
               r"произвёл оплату|произвел оплату|оплата|платёж|платеж|неоплата"],
        "en": [r"paid|pays?|payment|made the payment|to pay|unpaid|non-?payment"],
    },
    "signing": {
        "he": [r"נחתם|חתם|חתמו|חתמתי|חוזה נחתם"],
        "ru": [r"подписал|подписала|подписали|подписан|заключил договор|"
               r"заключено соглашение|был заключен|была заключена"],
        "en": [r"signed|was signed|concluded"],
    },
    "agreement": {
        "he": [r"הסכם|התחייבות|סיכמו|הוסכם|סוכם|תנאים"],
        "ru": [r"договорились|договорился|согласился|условились|соглашение|договор"],
        "en": [r"agreed|agreement was reached|the deal was|an agreement existed|"
               r"the agreement"],
    },
    "performance": {
        "he": [r"ביצע|ביצעתי|בוצע|העבודה בוצעה|השלמתי|הושלמה|סיימתי|הסתיימה"],
        "ru": [r"выполнил|выполнила|выполнили|выполнено|выполнена|завершил|завершено|закончил"],
        "en": [r"performed|completed|finished|carried out the work|done the work"],
    },
    "delivery": {
        "he": [r"מסר|נמסר|קיבלתי|התקבל|קניתי|קנה"],
        "ru": [r"передал|получил|доставил|выдал|купил|покупка"],
        "en": [r"delivered|received|handed over|purchased|bought|the purchase"],
    },
    "defect": {
        "he": [r"מקולקל|פגום|ליקוי|לא עובד|הפסיק לעבוד|תקול"],
        "ru": [r"маколкл|брак|дефект|не работает|сломан|неисправен|не работает|вышел из строя"],
        "en": [r"defective|broken|faulty|does not work|doesn't work|stopped working|malfunction"],
    },
    "notice": {
        "he": [r"הודעתי|הודעה|התראתי|דרשתי|פניתי"],
        "ru": [r"уведомил|сообщил|предупредил|написал жалобу|направил требование|потребовал"],
        "en": [r"notified|informed|complained|demanded|gave notice"],
    },
    "damage": {
        "he": [r"נזק|ניזוק|נשבר|נהרס"],
        "ru": [r"повредил|сломал|разбил|испортил|ущерб|поврежден|повреждён"],
        "en": [r"damaged|broke|ruined|the damage"],
    },
    "debt_denial": {
        "he": [r"מכחיש|הכחשה|טוען שאינו חייב|שולל את החוב"],
        "ru": [r"отрицает|отрицал задолженность|не признает долг|не признаёт|оспаривает долг"],
        "en": [r"denies the debt|denies owing|disputes the debt|does not acknowledge"],
    },
    "enrichment": {
        "he": [r"התעשר|התעשרות"],
        "ru": [r"обогатился|обогащение|получил выгоду"],
        "en": [r"enriched|benefited at"],
    },
    "ownership": {
        "he": [r"בבעלות|שייך"],
        "ru": [r"принадлежит|собственность"],
        "en": [r"owns|belongs to"],
    },
}

NEG_MARKERS = {
    "he": ["לא ", "אינ", "ללא", "בלי", "ולא ", "לא"],
    "ru": ["не ", "нет ", "никогда не", "ни разу не", "без "],
    "en": ["not ", "never ", "no ", "without ", "did not", "didn't", "hasn't",
           "haven't", "won't pay"],
}

# promise/obligation markers: the verb inside is NOT a factual performance
PROMISE_MARKERS = {
    "he": [r"התחייב", r"הבטיח", r"אמור לשלם", r"אמורה לשלם"],
    "ru": [r"обещал", r"обязался", r"должен был", r"должна была", r"собирался"],
    "en": [r"promised", r"agreed to pay", r"was supposed to", r"undertook to"],
}
DENIAL_MARKERS = {
    "he": [r"הכחיש", r"שולל"],
    "ru": [r"отрицает", r"отрицал", r"оспаривает"],
    "en": [r"denies", r"disputes", r"refuses to acknowledge"],
}
CONDITIONAL_MARKERS = {
    "he": [r"אם "],
    "ru": [r"если ", r"в случае "],
    "en": [r"if ", r"in case "],
}
QUOTED_MARKERS = {
    "he": [r"אמר ש", r"אמרה ש", r"טען ש", r"לדברי"],
    "ru": [r"сказал, что", r"сказала, что", r"заявил, что", r"по его словам",
           r"по словам", r"утверждает, что"],
    "en": [r"said that", r"claims that", r"according to him", r"according to her",
           r"he told me", r"she told me"],
}
PARTIAL_MARKERS = {
    "he": [r"חלקית", r"בחלקו", r"מקצת", r"מתוך הסכום", r"מתוך החוב"],
    "ru": [r"частично", r"часть суммы", r"часть долга", r"от суммы",
           r"из суммы", r"часть оплаты"],
    "en": [r"partially", r"part of the amount", r"of the debt",
           r"of the amount", r"of the price"],
}
PARTY_SELF = {
    # first-person markers to bind author==subject when text is 1st person
    "he": [r"עבדתי", r"שילמתי", r"קניתי", r"הודעתי", r"ביצעתי", r"אני"],
    "ru": [r"я ", r"мной ", r"мне "],
    "en": [r"i ", r"my "],
}

AMOUNT_RE = re.compile(
    r"([\d][\d,]*(?:\.\d{1,2})?)\s*(?:ש״ח|ש\"ח|שקל|₪|ILS|shekel|шекел|руб|shekels)", re.I)
TIME_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
NEG_WINDOW = 6  # tokens


def detect_language(text: str) -> str:
    if not text:
        return "unknown"
    if re.search(r"[\u0590-\u05FF]", text):
        return "he"
    if re.search(r"[\u0400-\u04FF]", text):
        return "ru"
    if re.search(r"[A-Za-z]", text):
        return "en"
    return "unknown"


def _tokens(text: str) -> List[str]:
    return text.split()


# NEGATION clause separators: a negation marker applies only within the
# same clause segment as the verb (handles "не отрицает, что не оплатил")
NEG_CLAUSE_RE = re.compile(
    r"[,;]|(?:\sчто\s|\sthat\s|\sאמר\s|\sאמרה\s|\sטען\s|\sש\s)", re.I)
# PROMISE scope separators: a promise marker wraps verbs only until the
# nearest conjunction/clause boundary ("обещал оплатить и не оплатил",
# "הבטיח לשלם ולא שילם")
PROMISE_SCOPE_RE = re.compile(
    r"[,;]|(?:\sчто\s|\sthat\s|\sאמר\s|\sאמרה\s|\sטען\s|\sש\s"
    r"|\sи\s|\sно\s|\sand\s|\sbut\s|\swhile\s"
    r"|(?<=\s)ו(?:לא|גם|אבל)(?=\s))", re.I)


def _negated_for(text: str, lang: str, position: int) -> bool:
    """True when a negation marker sits within NEG_WINDOW tokens before the
    verb position AND in the same clause segment.  Overlapping markers
    ("did not" vs "not ") are counted once (longest first, consumed).
    Double negation resolves by parity."""
    prefix = text[:position]
    # negation scope: the clause segment containing the verb
    segments = NEG_CLAUSE_RE.split(prefix)
    seg = segments[-1] if segments else prefix
    window = seg.split()[-NEG_WINDOW:]
    work = " " + " ".join(window).lower() + " "
    markers = sorted(NEG_MARKERS.get(lang, NEG_MARKERS["en"]),
                     key=len, reverse=True)
    negs = 0
    for m in markers:
        n = len(re.findall(re.escape(m.lower()), work))
        if n:
            negs += n
            # consume matched spans so shorter overlapping markers don't recount
            work = re.sub(re.escape(m.lower()), " ", work)
    return (negs % 2) == 1


def _first_match(text: str, patterns: List[str]) -> Optional[Tuple[str, int, int]]:
    best = None
    for pat in patterns:
        m = re.search(pat, text, re.I)
        if m and (best is None or m.start() < best[1]):
            best = (pat, m.start(), m.end())
    return best


def parse_statement(statement_id: str, text: str, author: str,
                   subject_hint: Optional[str] = None,
                   language: Optional[str] = None) -> SemanticParse:
    """Parse one statement into structured assertions (pattern engine).

    ``subject_hint``: the party the statement is ABOUT when known from the
    case structure (e.g. the respondent in a claim narrative).  First-person
    markers override the hint: the author speaks about themselves.
    """
    lang = language or detect_language(text)
    parse = SemanticParse(statement_id=statement_id, language=lang)
    if lang == "unknown":
        return parse
    low = " " + text.lower() + " "

    # modality detection first (a promise wraps the verb)
    # NOTE: markers are matched against the ORIGINAL text (positions must
    # align with the action-verb positions); matching is case-insensitive
    promise = _first_match(text, PROMISE_MARKERS.get(lang, []))
    denial = _first_match(text, DENIAL_MARKERS.get(lang, []))
    conditional = _first_match(text, CONDITIONAL_MARKERS.get(lang, []))
    quoted = bool(_first_match(low, QUOTED_MARKERS.get(lang, [])))
    partial = bool(_first_match(low, PARTIAL_MARKERS.get(lang, [])))
    amount_matches = [(m.start(), Decimal(m.group(1).replace(",", "")))
                     for m in AMOUNT_RE.finditer(text)]
    time_m = TIME_RE.search(text)

    # subject: first-person => author; explicit opponent markers => other party
    other = "B" if author == "A" else "A"
    subject = subject_hint or other
    for pat in PARTY_SELF.get(lang, []):
        if re.search(pat, low):
            subject = author
            break

    # collect EVERY occurrence of every action pattern: multiple acts in
    # one statement ("paid a deposit and never paid the balance") produce
    # multiple assertions
    candidates: List[Tuple[int, str, str, int]] = []  # (pos, action, ...)
    for action, per_lang in ACTION_PATTERNS.items():
        for pat in per_lang.get(lang, []):
            for m in re.finditer(pat, text, re.I):
                candidates.append((m.start(), action, pat, m.end()))
    if not candidates:
        return parse
    candidates.sort(key=lambda c: (c[0], c[1]))

    def _same_clause(pos_a: int, pos_b: int) -> bool:
        """Two positions share a promise scope segment."""
        lo, hi = min(pos_a, pos_b), max(pos_a, pos_b)
        return not PROMISE_SCOPE_RE.search(text[lo:hi])

    for pos, action, _pat, _end in candidates:
        promise_scoped = (promise is not None and promise[1] < pos
                          and _same_clause(promise[1], pos))
        denial_scoped = (denial is not None and denial[1] <= pos
                         and _same_clause(denial[1], pos))
        if denial_scoped and action == "debt_denial":
            modality, negated = "denial", False
        elif promise_scoped and action in ("payment", "performance",
                                           "delivery"):
            # a promise is not a performance: obligation semantics; the
            # promise marker wraps only verbs in ITS OWN clause
            modality, negated = "promise", False
        elif conditional and conditional[1] < pos and                 _same_clause(conditional[1], pos):
            modality, negated = "conditional", _negated_for(text, lang, pos)
        else:
            modality, negated = "factual", _negated_for(text, lang, pos)
        if quoted:
            modality = "reported" if modality == "factual" else modality
        # amount binds to THIS occurrence: the closest amount after the
        # verb, else the closest before it
        after = [amt for apos, amt in amount_matches if apos >= pos]
        before = [amt for apos, amt in amount_matches if apos < pos]
        amount = after[0] if after else (before[-1] if before else None)
        parse.assertions.append(SemanticAssertion(
            assertion_id=f"SA-{uuid.uuid4().hex[:10]}",
            statement_id=statement_id,
            author=author, subject=subject, action=action,
            negated=negated, modality=modality, partial=partial,
            quoted=quoted, amount=amount,
            time=time_m.group(0) if time_m else None,
            language=lang, source_text=text[:200]))
    # de-duplicate identical structured assertions (multi-pattern matches)
    seen, uniq = set(), []
    for a in parse.assertions:
        key = (a.subject, a.action, a.negated, a.modality, a.partial, a.amount)
        if key not in seen:
            seen.add(key)
            uniq.append(a)
    parse.assertions = uniq
    return parse


def parse_case_assertions(case, subject_hints: Optional[Dict[str, str]] = None) -> List[SemanticParse]:
    """Parse every statement of a case (deterministic)."""
    hints = subject_hints or {}
    out = []
    for sid, st in sorted(case.statements.items()):
        out.append(parse_statement(sid, st.text, st.party, hints.get(sid)))
    return out


# ---------------------------------------------------------------------------
# semantic element queries (consumed by the legal engine instead of keywords)
# ---------------------------------------------------------------------------

@dataclass
class ElementQuery:
    """Declarative element semantics: what assertions satisfy/refute it."""
    element_id: str
    satisfying: Dict[str, Optional[bool]]   # action -> required negated value
    refuting: Dict[str, Optional[bool]]
    satisfying_modalities: Tuple[str, ...] = ("factual",)
    refuting_modalities: Tuple[str, ...] = ("factual",)


ELEMENT_QUERIES = {
    "contract": ElementQuery(
        element_id="contract",
        satisfying={"signing": False, "agreement": False},
        refuting={"signing": True}),
    "performance": ElementQuery(
        element_id="performance",
        satisfying={"performance": False},
        refuting={"performance": True}),
    "non_payment": ElementQuery(
        element_id="non_payment",
        satisfying={"payment": True},          # payment did NOT happen
        refuting={"payment": False}),          # payment DID happen
    "transaction": ElementQuery(
        element_id="transaction",
        satisfying={"delivery": False, "signing": False},
        refuting={"delivery": True}),
    "defect": ElementQuery(
        element_id="defect",
        satisfying={"defect": False},
        refuting={"defect": True}),
    "notice": ElementQuery(
        element_id="notice",
        satisfying={"notice": False},
        refuting={}),
    "enrichment": ElementQuery(
        element_id="enrichment",
        satisfying={"enrichment": False},
        refuting={}),
    "at_claimants_expense": ElementQuery(
        element_id="at_claimants_expense",
        satisfying={"delivery": False},
        refuting={}),
    "no_legal_basis": ElementQuery(
        element_id="no_legal_basis",
        satisfying={"debt_denial": False},
        refuting={}),
    "duty": ElementQuery(
        element_id="duty",
        satisfying={"agreement": False},
        refuting={}),
    "breach": ElementQuery(
        element_id="breach",
        satisfying={"performance": False},
        refuting={}),
    "causation": ElementQuery(
        element_id="causation",
        satisfying={"damage": False},
        refuting={}),
    "damage": ElementQuery(
        element_id="damage",
        satisfying={"damage": False},
        refuting={}),
}


def evaluate_element(element_id: str, assertions: List[SemanticAssertion],
                     states_by_statement: Dict[str, str]) -> str:
    """Evaluate an element's state from semantic assertions.

    Returns ESTABLISHED | DISPUTED | CONTRADICTED | UNKNOWN.
    Only assertions of satisfying/refuting semantics in factual/reported
    modality count; promises/obligations/conditionals never satisfy a
    factual element; a CORROBORATED/ESTABLISHED/ADMITTED refuting
    assertion defeats the element (CONTRADICTED); party-asserted but
    uncorroborated support leaves it DISPUTED at best.
    """
    q = ELEMENT_QUERIES.get(element_id)
    if q is None:
        return "UNKNOWN"
    support, refutation = [], []
    for a in assertions:
        if a.modality not in q.satisfying_modalities and \
           a.modality not in ("reported",):
            continue
        for action, want_neg in q.satisfying.items():
            if a.action == action and (want_neg is None or a.negated == want_neg):
                support.append(a)
        for action, want_neg in q.refuting.items():
            if a.action == action and (want_neg is None or a.negated == want_neg):
                # a PARTIAL payment does not refute non_payment: only the
                # balance remains unpaid (the offset lives in the damages
                # engine, ТЗ-002 §10)
                if a.partial and action == "payment" and want_neg is False:
                    continue
                refutation.append(a)

    def proven(items: List[SemanticAssertion]) -> bool:
        # an assertion is proven when its statement is ESTABLISHED/ADMITTED
        return any(states_by_statement.get(x.statement_id, "ASSERTED")
                   in ("ESTABLISHED", "ADMITTED") for x in items)

    if proven(refutation):
        return "CONTRADICTED"
    if proven(support):
        if refutation:
            return "DISPUTED"   # conflicting unresolved assertions
        return "ESTABLISHED"
    if support or refutation:
        return "DISPUTED"
    return "UNKNOWN"


# ---------------------------------------------------------------------------
# LLM extraction hook (§7: propose, never decide)
# ---------------------------------------------------------------------------

LLM_EXTRACTION_SCHEMA = {
    "type": "object",
    "required": ["assertions"],
    "properties": {
        "assertions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["statement_id", "subject", "action", "negated",
                             "modality"],
                "properties": {
                    "statement_id": {"type": "string"},
                    "subject": {"enum": ["A", "B", "other"]},
                    "action": {"enum": list(ACTIONS)},
                    "negated": {"type": "boolean"},
                    "modality": {"enum": list(MODALITIES)},
                    "partial": {"type": "boolean"},
                    "quoted": {"type": "boolean"},
                    "amount": {"type": ["number", "null"]},
                },
            },
        }
    },
}


def validate_llm_extraction(payload: dict) -> List[SemanticAssertion]:
    """Schema-validate an LLM-proposed extraction into typed assertions.
    Raises ValueError on schema violations (invalid values are REJECTED,
    not coerced)."""
    if not isinstance(payload, dict) or "assertions" not in payload:
        raise ValueError("extraction payload must contain 'assertions'")
    out = []
    for i, a in enumerate(payload["assertions"]):
        if not isinstance(a, dict):
            raise ValueError(f"assertion {i}: not an object")
        for k in ("statement_id", "subject", "action", "negated", "modality"):
            if k not in a:
                raise ValueError(f"assertion {i}: missing '{k}'")
        if a["subject"] not in ("A", "B", "other"):
            raise ValueError(f"assertion {i}: bad subject")
        if a["action"] not in ACTIONS:
            raise ValueError(f"assertion {i}: bad action '{a['action']}'")
        if not isinstance(a["negated"], bool):
            raise ValueError(f"assertion {i}: negated must be boolean")
        if a["modality"] not in MODALITIES:
            raise ValueError(f"assertion {i}: bad modality")
        amount = a.get("amount")
        if amount is not None:
            try:
                amount = Decimal(str(amount))
            except Exception:
                raise ValueError(f"assertion {i}: bad amount")
        out.append(SemanticAssertion(
            assertion_id=f"SA-LLM-{uuid.uuid4().hex[:10]}",
            statement_id=str(a["statement_id"]),
            author=a.get("author", "A"),
            subject=a["subject"], action=a["action"],
            negated=a["negated"], modality=a["modality"],
            partial=bool(a.get("partial", False)),
            quoted=bool(a.get("quoted", False)),
            amount=amount,
            language=a.get("language", "unknown"),
            source_text="llm-extracted"))
    return out
