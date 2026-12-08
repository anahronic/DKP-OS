# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.settlement.engine — Settlement Engine (ТЗ §16).

Options: full compensation, partial compensation, return of property,
remediation of damage, re-performance, payment schedule, other lawful
ways.  Versions, counter-offers, explicit confirmation by each side,
history, export, e-signature hooks.

Discipline (ТЗ §16): an auto-generated agreement is NEVER presented as a
guaranteed enforceable judgment; qualified legal review of mediation/
arbitration/e-signature mechanisms is a pre-launch requirement (see
LEGAL_COMPLIANCE_REPORT.md).
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class SettlementTerm:
    term_id: str
    kind: str                 # payment | return_property | remediation | re_performance | schedule | other
    description: str
    amount: Optional[float] = None
    currency: str = "ILS"
    due_date: Optional[str] = None
    schedule: List[Dict] = field(default_factory=list)  # [{date, amount}]


@dataclass
class SettlementVersion:
    version_id: str
    version: int
    author: str                # "A" | "B" | "mediator"
    terms: List[SettlementTerm]
    note: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    confirmed_by: Dict[str, bool] = field(default_factory=dict)
    confirmed_at: Dict[str, float] = field(default_factory=dict)
    content_hash: Optional[str] = None   # SHA-256 of the version document

    def compute_hash(self) -> str:
        """Document hash of this version's content (terms + note): the
        exact text confirmed by a party is identified by this hash (§22)."""
        import hashlib as _h
        payload = {"version": self.version, "author": self.author,
                   "terms": [t.__dict__ for t in self.terms],
                   "note": self.note}
        from ..core.epistemic import canonical_json
        self.content_hash = _h.sha256(canonical_json(payload).encode(
            "utf-8")).hexdigest()
        return self.content_hash

    def as_dict(self) -> dict:
        if self.content_hash is None:
            self.compute_hash()
        return {
            "version_id": self.version_id, "version": self.version,
            "author": self.author,
            "terms": [t.__dict__ for t in self.terms],
            "note": self.note, "created_at": self.created_at,
            "confirmed_by": self.confirmed_by,
            "confirmed_at": self.confirmed_at,
            "content_hash": self.content_hash,
        }


class SettlementError(ValueError):
    pass


class SettlementProcess:
    """Versioned negotiation over one case's agreement."""

    def __init__(self, case_title: str):
        self.case_title = case_title
        self.versions: List[SettlementVersion] = []
        self.counter_history: List[dict] = []

    def propose(self, author: str, terms: List[SettlementTerm],
                note: Optional[str] = None) -> SettlementVersion:
        if author not in ("A", "B", "mediator"):
            raise SettlementError("author must be A, B or mediator")
        v = SettlementVersion(
            version_id=f"SV-{uuid.uuid4().hex[:10]}",
            version=len(self.versions) + 1,
            author=author, terms=terms, note=note,
            confirmed_by={})
        v.compute_hash()
        self.versions.append(v)
        return v

    def counter(self, author: str, terms: List[SettlementTerm],
                note: Optional[str] = None) -> SettlementVersion:
        self.counter_history.append({
            "by": author, "against_version": self.latest().version,
            "ts": time.time()})
        return self.propose(author, terms, note)

    def latest(self) -> SettlementVersion:
        if not self.versions:
            raise SettlementError("no versions proposed yet")
        return self.versions[-1]

    def confirm(self, version_id: str, party: str) -> None:
        """Confirm a specific version by its id (hash-identified content).
        Confirmations always attach to the exact version content: a later
        version (any change) is a NEW version with EMPTY confirmations —
        previous confirmations do not carry over (§22)."""
        v = next((x for x in self.versions if x.version_id == version_id), None)
        if v is None:
            raise SettlementError("unknown version")
        if party not in ("A", "B"):
            raise SettlementError("party must be A or B")
        v.confirmed_by[party] = True
        v.confirmed_at[party] = time.time()

    def version_status(self) -> dict:
        """Status of the latest version: content hash, confirmations,
        history of changes (§22: версия, хеш, подтверждения, время, история)."""
        if not self.versions:
            return {"state": "no_versions"}
        v = self.versions[-1]
        return {
            "state": "concluded" if self.is_concluded() else "pending",
            "version": v.version,
            "content_hash": v.content_hash or v.compute_hash(),
            "confirmed_by": dict(v.confirmed_by),
            "confirmed_at": dict(v.confirmed_at),
            "history": [{"version": x.version,
                         "content_hash": x.content_hash or x.compute_hash(),
                         "author": x.author,
                         "confirmed_by": dict(x.confirmed_by)}
                        for x in self.versions],
        }

    def is_concluded(self) -> bool:
        v = self.versions[-1] if self.versions else None
        return bool(v and v.confirmed_by.get("A") and v.confirmed_by.get("B"))

    EXPORT_STRINGS = {
        "he": {
            "title": "הסכם פשרה (טיוטה)",
            "version": "גרסה",
            "by": "נערך על ידי",
            "payment": "תשלום של",
            "by_date": "עד",
            "schedule": "לוח תשלומים:",
            "return_property": "החזרת נכס:",
            "remediation": "תיקון נזק:",
            "re_performance": "ביצוע חוזר:",
            "confirmed_a": "אושר על ידי א':",
            "confirmed_b": "אושר על ידי ב':",
            "yes": "כן", "no": "לא",
            "disclaimer": ("מסמך זה הוא טיוטת הסכם שנוצרה על ידי המערכת. "
                           "אינו פסק דין ואינו מובטח כאכיף. תקפות חתימה "
                           "אלקטרונית טעונה בדיקה לפי הדין החל לפני הסתמכות."),
            "hash": "חשיש מסמך",
        },
        "ru": {
            "title": "Соглашение об урегулировании (ПРОЕКТ)",
            "version": "Версия",
            "by": "составил",
            "payment": "Выплата",
            "by_date": "до",
            "schedule": "График платежей:",
            "return_property": "Возврат имущества:",
            "remediation": "Устранение ущерба:",
            "re_performance": "Повторное выполнение:",
            "confirmed_a": "Подтверждено стороной А:",
            "confirmed_b": "Подтверждено стороной Б:",
            "yes": "ДА", "no": "НЕТ",
            "disclaimer": ("Этот документ — сгенерированный системой проект "
                           "соглашения. Он не является судебным решением и не "
                           "гарантированно исполним. Действительность "
                           "электронной подписи должна быть установлена по "
                           "применимому праву."),
            "hash": "Хеш документа",
        },
        "en": {
            "title": "Settlement Agreement (DRAFT)",
            "version": "Version",
            "by": "authored by",
            "payment": "Payment of",
            "by_date": "by",
            "schedule": "Payment schedule:",
            "return_property": "Return of property:",
            "remediation": "Remediation:",
            "re_performance": "Re-performance:",
            "confirmed_a": "Confirmed by A:",
            "confirmed_b": "Confirmed by B:",
            "yes": "YES", "no": "NO",
            "disclaimer": ("This document is a system-generated settlement "
                           "draft. It is not a court judgment and is not "
                           "guaranteed enforceable as such. Electronic "
                           "signature validity must be established under "
                           "applicable law before reliance."),
            "hash": "Document hash",
        },
    }

    def export_text(self, lang: str = "en") -> str:
        """Trilingual human-readable export (§22: иврит, русский, английский).
        The export carries the version's content hash; confirmations inside
        the application are NOT presented as a qualified electronic
        signature (§22).  NOT an enforceable judgment."""
        s = self.EXPORT_STRINGS.get(lang, self.EXPORT_STRINGS["en"])
        if not self.versions:
            return "no settlement versions"
        v = self.latest()
        if v.content_hash is None:
            v.compute_hash()
        lines = [
            f"# {s['title']} — {self.case_title}",
            "",
            f"{s['version']} {v.version} ({s['by']} {v.author}) · "
            f"{s['hash']}: {v.content_hash[:16]}…",
            "",
        ]
        for t in v.terms:
            if t.kind == "payment" and t.amount:
                lines.append(f"- {s['payment']} {t.amount:,.2f} {t.currency}"
                             + (f" {s['by_date']} {t.due_date}" if t.due_date else ""))
            elif t.kind == "schedule":
                lines.append(f"- {s['schedule']}")
                for p in t.schedule:
                    lines.append(f"    - {p['date']}: {p['amount']:,.2f} {t.currency}")
            elif t.kind == "return_property":
                lines.append(f"- {s['return_property']} {t.description}")
            elif t.kind == "remediation":
                lines.append(f"- {s['remediation']} {t.description}")
            elif t.kind == "re_performance":
                lines.append(f"- {s['re_performance']} {t.description}")
            else:
                lines.append(f"- {t.description}")
        lines += [
            "",
            f"{s['confirmed_a']} {s['yes'] if v.confirmed_by.get('A') else s['no']}",
            f"{s['confirmed_b']} {s['yes'] if v.confirmed_by.get('B') else s['no']}",
            "",
            s["disclaimer"],
        ]
        return "\n".join(lines)


class SettlementEngine:
    """Generates settlement options from case materials (ТЗ §16)."""

    OPTION_KINDS = ("full_compensation", "partial_compensation",
                    "return_of_property", "remediation",
                    "re_performance", "payment_schedule", "other_lawful")

    def generate_options(self, case, forecast: dict) -> List[SettlementTerm]:
        opts: List[SettlementTerm] = []
        claims = [c for c in case.claims if c.party == "A"]
        total = sum(c.amount or 0 for c in claims)
        if total > 0:
            opts.append(SettlementTerm(
                term_id="OPT-full", kind="payment",
                description="full compensation of the claimed amount",
                amount=total))
            opts.append(SettlementTerm(
                term_id="OPT-partial-60", kind="payment",
                description="partial compensation (60%)",
                amount=round(total * 0.6, 2)))
            opts.append(SettlementTerm(
                term_id="OPT-schedule", kind="schedule",
                description="full amount in instalments",
                amount=total,
                schedule=[{"date": "+30d", "amount": round(total / 3, 2)},
                          {"date": "+60d", "amount": round(total / 3, 2)},
                          {"date": "+90d", "amount":
                              round(total - 2 * round(total / 3, 2), 2)}]))
        opts.append(SettlementTerm(
            term_id="OPT-return", kind="return_property",
            description="the disputed good/property is returned"))
        opts.append(SettlementTerm(
            term_id="OPT-remediate", kind="remediation",
            description="the damage is remedied by the respondent"))
        opts.append(SettlementTerm(
            term_id="OPT-reperform", kind="re_performance",
            description="the service is re-performed properly"))
        return opts

    def consequences_view(self, term: SettlementTerm,
                           court_forecast: dict) -> dict:
        """Show each side what the agreement means versus the state court
        alternative (ТЗ §16)."""
        return {
            "term": term.as_dict() if hasattr(term, "as_dict") else term.__dict__,
            "court_alternative": court_forecast,
            "comparison_note": (
                "settlement is immediate, cheaper and final; court is "
                "uncertain, slower and costly — the forecast is a model "
                "output, not a guarantee"),
        }
