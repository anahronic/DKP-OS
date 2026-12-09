# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Программа юридической валидации DKP Court в DKP OS (S-25 §8.5; изменение DKP OS).

Инфраструктура для проверки Court на реальных обезличенных делах — без заявлений о юридической достоверности:

* **импорт обезличенных дел** (``import_cases``): поля дела проверяются на прямые идентификаторы (номер
  удостоверения личности Израиля с контрольной цифрой, адрес почты, телефон, номер карты, IBAN); найденное —
  отказ с указанием поля, само значение в ответ не попадает;
* **разделение данных**: материалы дела и решение суда шифруются ключами дел Court (AES-256-GCM, разные области
  ключа) и лежат раздельно; путь оценки получает только материалы (``materials``), решения он не видит;
* **слепая проверка**: решение раскрывается (``reveal``) только после записанного прогноза; прогнозы — журнал
  только на дописывание с цепочкой хешей; после раскрытия дело нельзя переимпортировать, а прогноз, сделанный
  после раскрытия, в метрики не входит;
* **сравнение с решениями судов** и **измерение точности и неопределённости** (``report``): по уровням валидации
  отдельно (уровни не смешиваются), точность вместе с долей прогнозов (выборочное прогнозирование), интервал
  Уилсона, ошибка суммы, оценка Брайера и калибровка по частотам сценариев (это не эмпирические вероятности);
  дела, восстановленные по итоговому решению, в прогностические метрики не входят;
* **оценка независимыми юристами**: пакет для слепой оценки (``review_packet``: материалы и вывод системы без
  решения суда), оценки юристов по критериям (``add_reviews``) с пометкой, видел ли юрист решение; в отчёте —
  средние слепых оценок и согласие между юристами;
* **воспроизводимость** (``reproduce``): прогноз повторяется по записанному состоянию модели и сравнивается.

Статус Court в отчёте всегда «экспериментальный»: число и качество проверенных дел оценивают люди.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from typing import Callable, Dict, List, Optional

from .metrics import brier_score, calibration_bins, expected_calibration_error, wilson_interval
from .program import DECISION_FIELDS, LEVELS, REQUIRED_CASE_FIELDS

VERDICTS = ("grant", "grant_partial", "dismiss")
REVIEW_CRITERIA = ("legal_basis", "citations", "reasoning", "outcome")
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
MAX_CASES = 2000
MAX_TEXT = 200_000
STATUS = "experimental"
DISCLAIMER = ("DKP Court — экспериментальный инструмент. Показатели ниже измерены на загруженных делах и не "
              "подтверждают юридическую достоверность и пригодность для реальных судебных решений; выводы о "
              "качестве делают независимые юристы и исследования.")


class StudyError(ValueError):
    """Отказ программы валидации (код ``invalid_params``/``failed`` в DKP OS)."""

    def __init__(self, message, code="invalid_params"):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------- обезличивание
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<![\d])(?:\+972[-\s]?|0)(?:[23489]|5\d|7\d)[-\s]?\d{3}[-\s]?\d{4}(?![\d])")
DIGITS9 = re.compile(r"(?<![\d])\d{9}(?![\d])")
CARD = re.compile(r"(?<![\d])(?:\d[ -]?){13,19}(?![\d])")
IBAN = re.compile(r"\bIL\d{2}[ ]?(?:\d{4}[ ]?){4}\d{3}\b", re.IGNORECASE)


def _israeli_id(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(digits):
        n = int(ch) * (1 + i % 2)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


def identifier_findings(value, path="") -> List[dict]:
    """Прямые идентификаторы в данных дела: ``[{"field", "kind"}]``; значения не возвращаются."""
    out: List[dict] = []
    if isinstance(value, dict):
        for k, v in value.items():
            out += identifier_findings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            out += identifier_findings(v, f"{path}[{i}]")
    elif isinstance(value, str):
        kinds = set()
        if EMAIL.search(value):
            kinds.add("email")
        if PHONE.search(value):
            kinds.add("phone")
        if IBAN.search(value):
            kinds.add("iban")
        if any(_israeli_id(m.group()) for m in DIGITS9.finditer(value)):
            kinds.add("israeli_id")
        for m in CARD.finditer(value):
            digits = re.sub(r"[ -]", "", m.group())
            if 13 <= len(digits) <= 19 and _luhn(digits):
                kinds.add("payment_card")
        out += [{"field": path, "kind": k} for k in sorted(kinds)]
    return out


# ---------------------------------------------------------------------- хранилище
def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _text(value, name):
    if not isinstance(value, (str, list, dict)):
        raise StudyError(f"поле «{name}»: текст, список или объект")
    if len(json.dumps(value, ensure_ascii=False)) > MAX_TEXT:
        raise StudyError(f"поле «{name}» длиннее {MAX_TEXT} знаков")
    return value


class ValidationStudy:
    """Данные программы валидации в базе дел Court (``SecureCaseStore``): шифрование — его ключами, смена ключа
    дел перешифровывает и эти данные."""

    def __init__(self, case_store):
        self.cs = case_store
        self.db, self.vault = case_store.db, case_store.vault
        self._lock = getattr(case_store, "_lock", None) or threading.RLock()
        with self._lock:
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS validation_cases (
                case_id TEXT PRIMARY KEY,
                level INTEGER NOT NULL,
                materials BLOB NOT NULL,          -- AES-256-GCM, область validation:<id>
                materials_digest TEXT NOT NULL,
                decision BLOB,                    -- AES-256-GCM, область validation-decision:<id>
                decision_digest TEXT,
                reconstructed INTEGER NOT NULL DEFAULT 0,
                source_note TEXT NOT NULL DEFAULT '',
                imported_at REAL NOT NULL,
                revealed_at REAL
            );
            CREATE TABLE IF NOT EXISTS validation_predictions (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                case_id TEXT NOT NULL,
                created_at REAL NOT NULL,
                prediction TEXT NOT NULL,
                model_state TEXT NOT NULL,
                after_reveal INTEGER NOT NULL DEFAULT 0,
                prev_hash TEXT NOT NULL,
                hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS validation_reviews (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                case_id TEXT NOT NULL,
                reviewer TEXT NOT NULL,
                prediction_hash TEXT NOT NULL,
                scores TEXT NOT NULL,
                saw_decision INTEGER NOT NULL,
                notes BLOB,                       -- AES-256-GCM, область validation-review:<id>
                created_at REAL NOT NULL
            );
            """)
            self.db.commit()
        enc = getattr(case_store, "encrypted_columns", None)
        if enc is not None:
            for entry in (("validation_cases", "materials", "validation:"),
                          ("validation_cases", "decision", "validation-decision:"),
                          ("validation_reviews", "notes", "validation-review:")):
                if entry not in enc:
                    enc.append(entry)

    # -------------------------------------------------------------- импорт
    def import_cases(self, data: dict) -> dict:
        """Импорт набора ``{"cases": [...]}``. Дело: ``case_id`` (псевдоним), ``level`` (1–6), поля
        ``category``, ``facts``, ``chronology``, ``claims``, ``evidence_summary``, необязательно ``filing_date``
        (ГГГГ-ММ-ДД), ``decision`` (``verdict`` — grant/grant_partial/dismiss, ``awarded_amount``,
        ``decision_date``), ``reconstructed_from_decision``, ``source_note``. Набор проверяется целиком: при любой
        ошибке не импортируется ничего."""
        cases = data.get("cases") if isinstance(data, dict) else None
        if not isinstance(cases, list) or not cases:
            raise StudyError("ожидается объект {\"cases\": [...]} с делами")
        if len(cases) > MAX_CASES:
            raise StudyError(f"не больше {MAX_CASES} дел за один импорт")
        rows, problems, seen = [], [], set()
        for i, case in enumerate(cases):
            try:
                rows.append(self._prepare(case, seen))
            except StudyError as e:
                problems.append(f"дело {i + 1}: {e}")
        if problems:
            raise StudyError("; ".join(problems[:20]) + (f" (и ещё {len(problems) - 20})" if len(problems) > 20 else ""))
        with self._lock:
            for r in rows:
                if self.db.execute("SELECT 1 FROM validation_predictions WHERE case_id=?",
                                   (r["case_id"],)).fetchone():
                    raise StudyError(f"дело {r['case_id']}: прогноз уже записан — замена материалов или решения "
                                     f"нарушила бы слепую проверку")
            for r in rows:
                self.db.execute(
                    "INSERT OR REPLACE INTO validation_cases (case_id, level, materials, materials_digest, decision, "
                    "decision_digest, reconstructed, source_note, imported_at, revealed_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                    (r["case_id"], r["level"],
                     self.vault.encrypt("validation:" + r["case_id"], _canon(r["materials"])),
                     _digest(r["materials"]),
                     self.vault.encrypt("validation-decision:" + r["case_id"], _canon(r["decision"]))
                     if r["decision"] else None,
                     _digest(r["decision"]) if r["decision"] else None,
                     int(r["reconstructed"]), r["source_note"], time.time()))
            self.db.commit()
        levels: Dict[int, int] = {}
        for r in rows:
            levels[r["level"]] = levels.get(r["level"], 0) + 1
        return {"imported": len(rows), "levels": {str(k): v for k, v in sorted(levels.items())},
                "with_decision": sum(1 for r in rows if r["decision"])}

    def _prepare(self, case, seen) -> dict:
        if not isinstance(case, dict):
            raise StudyError("дело — объект")
        cid = case.get("case_id")
        if not isinstance(cid, str) or not SAFE_ID.match(cid):
            raise StudyError("case_id — псевдоним: латинские буквы, цифры, «_.-», до 100 знаков")
        if cid in seen:
            raise StudyError(f"case_id {cid} повторяется")
        seen.add(cid)
        level = case.get("level")
        if level not in LEVELS or isinstance(level, bool):
            raise StudyError(f"{cid}: level — одно из {sorted(LEVELS)}")
        for f in REQUIRED_CASE_FIELDS:
            if f not in case:
                raise StudyError(f"{cid}: нет поля «{f}»")
        materials = {f: _text(case[f], f) for f in REQUIRED_CASE_FIELDS}
        filing = case.get("filing_date")
        if filing is not None:
            if not isinstance(filing, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", filing):
                raise StudyError(f"{cid}: filing_date — ГГГГ-ММ-ДД")
            materials["filing_date"] = filing
        decision = case.get("decision")
        if decision is not None:
            if not isinstance(decision, dict) or any(f not in decision for f in DECISION_FIELDS):
                raise StudyError(f"{cid}: decision — объект с полями {', '.join(DECISION_FIELDS)}")
            if decision["verdict"] not in VERDICTS:
                raise StudyError(f"{cid}: decision.verdict — одно из {', '.join(VERDICTS)}")
            amount = decision["awarded_amount"]
            if amount is not None and (isinstance(amount, bool) or not isinstance(amount, (int, float))
                                       or amount < 0 or not math.isfinite(amount)):
                raise StudyError(f"{cid}: decision.awarded_amount — неотрицательное число или null")
            decision = {f: decision[f] for f in DECISION_FIELDS}
        elif level >= 4:
            raise StudyError(f"{cid}: для уровней 4–6 нужно решение суда (оно хранится скрыто)")
        found = identifier_findings(materials) + identifier_findings(decision or {}, "decision")
        note = case.get("source_note") or ""
        if not isinstance(note, str):
            raise StudyError(f"{cid}: source_note — строка")
        found += identifier_findings(note, "source_note")
        if found:
            where = ", ".join(sorted({f"{f['field']} ({f['kind']})" for f in found}))
            raise StudyError(f"{cid}: дело не обезличено — {where}")
        return {"case_id": cid, "level": level, "materials": materials, "decision": decision,
                "reconstructed": bool(case.get("reconstructed_from_decision")), "source_note": note[:500]}

    # -------------------------------------------------------------- путь оценки
    def materials(self, case_id: str) -> dict:
        """Материалы дела для оценки — без решения суда (слепая проверка)."""
        row = self._row(case_id)
        data = json.loads(self.vault.decrypt("validation:" + case_id, row["materials"]))
        if _digest(data) != row["materials_digest"]:
            raise StudyError(f"{case_id}: материалы не совпадают с записанным хешем", "failed")
        return data

    def _row(self, case_id):
        with self._lock:
            row = self.db.execute("SELECT * FROM validation_cases WHERE case_id=?", (case_id,)).fetchone()
        if row is None:
            raise StudyError(f"нет дела валидации {case_id}")
        return row

    def case_ids(self, level: Optional[int] = None) -> List[str]:
        with self._lock:
            q = "SELECT case_id FROM validation_cases" + (" WHERE level=?" if level else "") + " ORDER BY case_id"
            return [r[0] for r in self.db.execute(q, (level,) if level else ())]

    def record_prediction(self, case_id: str, prediction: dict, model_state: dict) -> dict:
        """Записать прогноз (только дописывание; звено цепочки хешей). ``prediction``: ``verdict`` или
        ``abstain`` (причина), необязательно ``frequencies`` и ``awarded_amount``."""
        row = self._row(case_id)
        if not isinstance(prediction, dict) or not (prediction.get("verdict") in VERDICTS
                                                     or isinstance(prediction.get("abstain"), str)):
            raise StudyError("прогноз: verdict из списка или abstain с причиной")
        with self._lock:
            last = self.db.execute("SELECT hash FROM validation_predictions ORDER BY seq DESC LIMIT 1").fetchone()
            prev = last[0] if last else "0" * 64
            created = time.time()
            after = row["revealed_at"] is not None
            body = {"case_id": case_id, "created_at": created, "prediction": prediction,
                    "model_state": model_state, "after_reveal": after, "prev_hash": prev}
            h = _digest(body)
            self.db.execute("INSERT INTO validation_predictions (case_id, created_at, prediction, model_state, "
                            "after_reveal, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
                            (case_id, created, json.dumps(prediction, ensure_ascii=False, sort_keys=True),
                             json.dumps(model_state, ensure_ascii=False, sort_keys=True), int(after), prev, h))
            self.db.commit()
        return {"case_id": case_id, "hash": h, "after_reveal": after}

    def prediction(self, case_id: str, blind_only: bool = True) -> Optional[dict]:
        """Первый прогноз по делу (до раскрытия, если ``blind_only``)."""
        q = ("SELECT * FROM validation_predictions WHERE case_id=?" + (" AND after_reveal=0" if blind_only else "")
             + " ORDER BY seq LIMIT 1")
        with self._lock:
            r = self.db.execute(q, (case_id,)).fetchone()
        if r is None:
            return None
        return {"case_id": case_id, "prediction": json.loads(r["prediction"]),
                "model_state": json.loads(r["model_state"]), "hash": r["hash"], "after_reveal": bool(r["after_reveal"]),
                "created_at": r["created_at"]}

    def verify_chain(self) -> dict:
        """Проверка журнала прогнозов: цепочка хешей не нарушена (прогнозы не изменены и не удалены из середины)."""
        prev, n = "0" * 64, 0
        with self._lock:
            rows = self.db.execute("SELECT * FROM validation_predictions ORDER BY seq").fetchall()
        for r in rows:
            body = {"case_id": r["case_id"], "created_at": r["created_at"],
                    "prediction": json.loads(r["prediction"]), "model_state": json.loads(r["model_state"]),
                    "after_reveal": bool(r["after_reveal"]), "prev_hash": r["prev_hash"]}
            if r["prev_hash"] != prev or _digest(body) != r["hash"]:
                return {"ok": False, "predictions": n, "broken_at": r["seq"]}
            prev, n = r["hash"], n + 1
        return {"ok": True, "predictions": n, "head": prev}

    # -------------------------------------------------------------- раскрытие и оценки
    def reveal(self, case_id: str) -> Optional[dict]:
        """Решение суда — только после прогноза, записанного до раскрытия; момент раскрытия запоминается."""
        row = self._row(case_id)
        if self.prediction(case_id) is None:
            raise StudyError(f"{case_id}: решение раскрывается только после записанного прогноза")
        if row["decision"] is None:
            return None
        decision = json.loads(self.vault.decrypt("validation-decision:" + case_id, row["decision"]))
        if _digest(decision) != row["decision_digest"]:
            raise StudyError(f"{case_id}: решение не совпадает с записанным хешем", "failed")
        if row["revealed_at"] is None:
            with self._lock:
                self.db.execute("UPDATE validation_cases SET revealed_at=? WHERE case_id=? AND revealed_at IS NULL",
                                (time.time(), case_id))
                self.db.commit()
        return decision

    def review_packet(self, case_id: str) -> dict:
        """Пакет для независимого юриста: материалы и вывод системы, без решения суда."""
        pred = self.prediction(case_id)
        if pred is None:
            raise StudyError(f"{case_id}: прогноза ещё нет — оценивать нечего")
        return {"case_id": case_id, "materials": self.materials(case_id), "system_output": pred["prediction"],
                "prediction_hash": pred["hash"], "criteria": list(REVIEW_CRITERIA), "scale": "1–5",
                "instructions": ("Оцените вывод системы по каждому критерию от 1 до 5, не зная решения суда. "
                                 "Укажите saw_decision=true, если решение вам известно."),
                "status": STATUS}

    def add_reviews(self, reviews: list) -> dict:
        """Оценки юристов: ``[{"case_id", "reviewer", "scores": {критерий: 1–5}, "saw_decision", "notes"}]``;
        оценка относится к конкретному прогнозу (``prediction_hash``, по умолчанию — первый прогноз дела)."""
        if not isinstance(reviews, list) or not reviews or len(reviews) > MAX_CASES * 5:
            raise StudyError("оценки — непустой список")
        rows = []
        for i, rv in enumerate(reviews):
            if not isinstance(rv, dict):
                raise StudyError(f"оценка {i + 1}: объект")
            cid, who = rv.get("case_id"), rv.get("reviewer")
            if not isinstance(who, str) or not SAFE_ID.match(who):
                raise StudyError(f"оценка {i + 1}: reviewer — псевдоним юриста (латиница, цифры, «_.-»)")
            pred = self.prediction(cid) if isinstance(cid, str) else None
            if pred is None:
                raise StudyError(f"оценка {i + 1}: нет прогноза по делу {cid!r}")
            ph = rv.get("prediction_hash") or pred["hash"]
            with self._lock:
                if not self.db.execute("SELECT 1 FROM validation_predictions WHERE case_id=? AND hash=?",
                                       (cid, ph)).fetchone():
                    raise StudyError(f"оценка {i + 1}: прогноз {ph[:12]}… не относится к делу {cid}")
            scores = rv.get("scores")
            if (not isinstance(scores, dict) or not scores or set(scores) - set(REVIEW_CRITERIA)
                    or any(isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 5 for v in scores.values())):
                raise StudyError(f"оценка {i + 1}: scores — {{критерий: 1–5}}, критерии: {', '.join(REVIEW_CRITERIA)}")
            saw = rv.get("saw_decision")
            if not isinstance(saw, bool):
                raise StudyError(f"оценка {i + 1}: saw_decision — true или false")
            notes = rv.get("notes") or ""
            if not isinstance(notes, str) or len(notes) > 20000:
                raise StudyError(f"оценка {i + 1}: notes — строка до 20000 знаков")
            rows.append((cid, who, ph, scores, saw, notes))
        with self._lock:
            for cid, who, ph, scores, saw, notes in rows:
                self.db.execute("INSERT INTO validation_reviews (case_id, reviewer, prediction_hash, scores, "
                                "saw_decision, notes, created_at) VALUES (?,?,?,?,?,?,?)",
                                (cid, who, ph, json.dumps(scores, sort_keys=True), int(saw),
                                 self.vault.encrypt("validation-review:" + cid, notes.encode("utf-8"))
                                 if notes else None, time.time()))
            self.db.commit()
        return {"added": len(rows)}

    # -------------------------------------------------------------- отчёт
    def status(self) -> dict:
        with self._lock:
            levels = {str(r[0]): r[1] for r in self.db.execute(
                "SELECT level, COUNT(*) FROM validation_cases GROUP BY level ORDER BY level")}
            n = self.db.execute("SELECT COUNT(*) FROM validation_cases").fetchone()[0]
            predicted = self.db.execute("SELECT COUNT(DISTINCT case_id) FROM validation_predictions "
                                        "WHERE after_reveal=0").fetchone()[0]
            revealed = self.db.execute("SELECT COUNT(*) FROM validation_cases WHERE revealed_at IS NOT NULL"
                                       ).fetchone()[0]
            reviews = self.db.execute("SELECT COUNT(*) FROM validation_reviews").fetchone()[0]
        return {"status": STATUS, "cases": n, "levels": levels, "predicted": predicted, "revealed": revealed,
                "reviews": reviews, "chain": self.verify_chain(), "disclaimer": DISCLAIMER}

    def report(self, level: Optional[int] = None) -> dict:
        """Сравнение прогнозов с решениями судов по уровням (раскрывает решения дел с прогнозом)."""
        if level is not None and level not in LEVELS:
            raise StudyError(f"level — одно из {sorted(LEVELS)}")
        levels = [level] if level else sorted({r for r in self._levels()})
        return {"status": STATUS, "disclaimer": DISCLAIMER, "chain": self.verify_chain(),
                "levels": {str(lv): self._level_report(lv) for lv in levels}}

    def _levels(self):
        with self._lock:
            return [r[0] for r in self.db.execute("SELECT DISTINCT level FROM validation_cases")]

    def _level_report(self, level: int) -> dict:
        outcomes, abstain, amounts, probs, reconstructed, no_decision, unpredicted = [], {}, [], [], 0, 0, 0
        for cid in self.case_ids(level):
            row = self._row(cid)
            pred = self.prediction(cid)
            if pred is None:
                unpredicted += 1
                continue
            if row["reconstructed"]:
                reconstructed += 1          # восстановлено по итоговому решению — не независимый прогноз
                continue
            decision = self.reveal(cid)
            if decision is None:
                no_decision += 1
                continue
            p = pred["prediction"]
            if p.get("verdict") not in VERDICTS:
                reason = str(p.get("abstain") or "abstained")[:200]
                abstain[reason] = abstain.get(reason, 0) + 1
                outcomes.append(None)
                continue
            outcomes.append((p["verdict"], decision["verdict"]))
            freq = p.get("frequencies") or {}
            if freq:
                probs.append((freq, decision["verdict"]))
            if p.get("awarded_amount") is not None and decision.get("awarded_amount") is not None:
                amounts.append((float(p["awarded_amount"]), float(decision["awarded_amount"])))
        predicted = [o for o in outcomes if o is not None]
        correct = sum(1 for a, b in predicted if a == b)
        scored = len(outcomes)
        out = {"name": LEVELS[level], "cases_scored": scored, "predicted": len(predicted),
               "abstained": scored - len(predicted), "abstention_reasons": abstain,
               "prediction_rate": (len(predicted) / scored) if scored else None,
               "accuracy": (correct / len(predicted)) if predicted else None,
               "accuracy_ci95": list(wilson_interval(correct, len(predicted))) if predicted else None,
               "excluded": {"reconstructed_from_decision": reconstructed, "no_decision": no_decision,
                            "not_predicted": unpredicted},
               "confusion": _confusion(predicted)}
        if amounts:
            errs = [abs(a - b) for a, b in amounts]
            out["award_mae"] = sum(errs) / len(errs)
            out["award_cases"] = len(amounts)
        if probs:
            flat_p, flat_o, top_p, top_o = [], [], [], []
            for freq, actual in probs:
                for v in VERDICTS:
                    flat_p.append(float(freq.get(v, 0.0)))
                    flat_o.append(1 if v == actual else 0)
                best = max(VERDICTS, key=lambda v: freq.get(v, 0.0))
                top_p.append(float(freq.get(best, 0.0)))
                top_o.append(1 if best == actual else 0)
            out["brier_score"] = brier_score(flat_p, flat_o) * len(VERDICTS)
            out["calibration_error"] = expected_calibration_error(calibration_bins(top_p, top_o))
            out["probability_note"] = ("частоты исходов в сценариях модели, а не эмпирические вероятности; "
                                       "калибровка показывает, насколько они расходятся с решениями")
        out["experts"] = self._experts(level)
        return out

    def _experts(self, level: int) -> dict:
        ids = set(self.case_ids(level))
        with self._lock:
            rows = [r for r in self.db.execute("SELECT case_id, reviewer, scores, saw_decision FROM validation_reviews")
                    if r[0] in ids]
        blind = [r for r in rows if not r[3]]
        means = {}
        for c in REVIEW_CRITERIA:
            vals = [json.loads(r[2])[c] for r in blind if c in json.loads(r[2])]
            if vals:
                means[c] = {"mean": sum(vals) / len(vals), "n": len(vals)}
        by_case: Dict[tuple, Dict[str, int]] = {}
        for r in blind:
            for c, v in json.loads(r[2]).items():
                by_case.setdefault((r[0], c), {})[r[1]] = v
        pairs = exact = 0
        diffs = []
        for scores in by_case.values():
            vals = list(scores.values())
            for i in range(len(vals)):
                for j in range(i + 1, len(vals)):
                    pairs += 1
                    exact += vals[i] == vals[j]
                    diffs.append(abs(vals[i] - vals[j]))
        return {"reviews": len(rows), "blind_reviews": len(blind), "reviewers": len({r[1] for r in rows}),
                "blind_means": means,
                "agreement": {"pairs": pairs, "exact": (exact / pairs) if pairs else None,
                              "mean_abs_diff": (sum(diffs) / len(diffs)) if diffs else None}}

    # -------------------------------------------------------------- воспроизводимость
    def reproduce(self, case_id: str, predictor: Callable[[dict, dict], tuple]) -> dict:
        """Повторить первый прогноз по записанному состоянию модели и сравнить с ним."""
        pred = self.prediction(case_id, blind_only=False)
        if pred is None:
            raise StudyError(f"{case_id}: прогноза нет")
        again, state = predictor(self.materials(case_id), pred["model_state"].get("parameters") or {})
        same_state = {k: v for k, v in state.items() if k != "created"} == \
            {k: v for k, v in pred["model_state"].items() if k != "created"}
        return {"case_id": case_id, "reproducible": again == pred["prediction"], "same_model_state": same_state,
                "recorded": pred["prediction"], "repeated": again,
                "model_state": {"recorded": pred["model_state"], "now": state}}


def _canon(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _confusion(pairs) -> Dict[str, Dict[str, int]]:
    out = {p: {a: 0 for a in VERDICTS} for p in VERDICTS}
    for p, a in pairs:
        out[p][a] += 1
    return out


# ---------------------------------------------------------------------- прогноз Court
def court_predictor(app, corpus_state: Optional[dict] = None) -> Callable[[dict, dict], tuple]:
    """Прогноз движком Court по материалам дела валидации, без записи дела в хранилище дел пользователя.

    Детерминирован: дата подачи — из материалов (``filing_date``), иначе фиксированная; начальное значение
    генератора — из хеша материалов. При недостаточном нормативном покрытии категории — отказ от прогноза
    (``abstain``), а не угадывание. Возвращает ``(prediction, model_state)``."""
    from ..agents.analyzer import analyze_intake
    from ..case.case_builder import Case, Claim, DamageAssessment, Party
    from ..case.evidence import EvidenceGraph

    def predict(materials: dict, parameters: dict) -> tuple:
        n_runs = int(parameters.get("n_runs") or 10)
        filing = materials.get("filing_date") or "2026-01-01"
        mdigest = _digest(materials)
        seed = int(mdigest[:8], 16) % (2 ** 31)
        text = "\n".join(_flat(materials.get(k)) for k in ("facts", "chronology", "claims", "evidence_summary"))
        analysis = analyze_intake(text[:20000], app.jurisdiction)
        case = Case(case_id="VAL-" + mdigest[:12], title="validation", user_description=text[:20000],
                    case_type=analysis.category if analysis.category != "needs_clarification" else "small_claim")
        case.add_party(Party("A", "claimant"))
        case.add_party(Party("B", "respondent"))
        for fact in analysis.facts:
            case.add_statement(fact, party="A")
        amount = max(analysis.amounts_found) if analysis.amounts_found else None
        if analysis.category != "needs_clarification":
            for coa in analysis.possible_claims:
                case.add_claim(Claim(claim_id=f"CL-{len(case.claims) + 1:03d}", party="A", kind=coa["action_id"],
                                     amount=amount, legal_basis=[{"doc_uid": e["doc_uid"], "article": e["article"]}
                                                                 for e in coa["elements"]][:3]))
        if amount:
            case.damages.append(DamageAssessment(kind="material", description="claimed damages", amount=amount))
        state = {"parameters": {"n_runs": n_runs}, "filing_date": filing, "seed": seed, "materials_digest": mdigest,
                 "category": case.case_type, "components": dict(app.simulator.component_versions),
                 "corpus": corpus_state or {}}
        cov = app.coverage.report(case.case_type)["categories"].get(case.case_type)
        if cov is None or not cov.get("sufficient_for_reliable_forecast"):
            return {"abstain": "недостаточное нормативное покрытие категории " + case.case_type}, state
        if not case.claims:
            return {"abstain": "в материалах не найдено требований с нормативным основанием"}, state
        rep = app.simulator.run_series(case, EvidenceGraph(), n_runs=n_runs, filing_date=filing, base_seed=seed)
        freq = {v: float(rep.outcome_frequency.get(v, 0.0)) for v in VERDICTS}
        verdict = max(VERDICTS, key=lambda v: (freq[v], -VERDICTS.index(v)))
        prediction = {"verdict": verdict, "frequencies": freq,
                      "awarded_amount": round(rep.award_mean, 2) if rep.award_mean is not None else None,
                      "citations": [b for c in case.claims for b in c.legal_basis][:10]}
        return prediction, state
    return predict


def _flat(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_flat(v) for v in value)
    if isinstance(value, dict):
        return "\n".join(f"{k}: {_flat(v)}" for k, v in value.items())
    return str(value)
