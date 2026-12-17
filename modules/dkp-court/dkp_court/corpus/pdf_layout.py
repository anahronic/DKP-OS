# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Текст официальных публикаций законов из PDF (PyMuPDF) с восстановлением строк и колонок.

Публикации «Решумот» набраны справа налево с заголовками статей на полях. Нарезка статей
(``segment_hebrew_articles``) рассчитана на строку вида «… בית (א) .60»: номер статьи — в конце строки
основного текста в зрительном порядке. Простое извлечение PyMuPDF либо отрывает номер от строки, либо
склеивает его с заголовком на полях; pypdf на части публикаций выдаёт по слову в строке.

Здесь строки собираются по координатам слов: слова одной базовой линии упорядочиваются слева направо и
делятся на колонки по широким промежуткам. Порог промежутка зависит от набора, поэтому пробуется
несколько порогов и выбирается тот, при котором номера статей образуют самую длинную возрастающую
последовательность (статьи закона идут по порядку). Выбор и его оценка записываются.

**Безопасность.** PDF, полученный пользователем, — недоверенный документ, а код DKP Court — исходная
реализация поставщика. В DKP OS и то и другое выполняется только в изолированной среде: тесты Court идут
в песочнице Sandbox Manager целиком (``tests/test_court_module.py``), запуск модуля — отдельным
процессом в песочнице. Поэтому разбор здесь — в процессе, уже изолированном снаружи.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import os
import statistics
import tempfile
from typing import Callable, Dict, List, Optional, Tuple

GAP_FACTORS = (1.5, 2.0, 2.5, 3.0, 4.0)
LINE_TOLERANCE = 0.25
EXTRACTOR = "pymupdf-layout"


def pdf_words(path: str) -> List[dict]:
    """Координаты слов ``[x0, y0, x1, y1, текст]`` по страницам."""
    import pymupdf
    pages = []
    with pymupdf.open(path) as doc:
        for page in doc:
            pages.append({"words": [[w[0], w[1], w[2], w[3], w[4]] for w in page.get_text("words", sort=False)]})
    return pages


def lines_from_words(pages: List[dict], gap_factor: float, tolerance: float = LINE_TOLERANCE) -> List[str]:
    """Строки по базовым линиям; внутри строки — слева направо; широкий промежуток — новая колонка."""
    out: List[str] = []
    for page in pages:
        words = [w for w in page["words"] if w[4].strip()]
        if not words:
            continue
        height = statistics.median(max(w[3] - w[1], 0.1) for w in words)
        words.sort(key=lambda w: (w[3], w[0]))
        rows, row, base = [], [], None
        for w in words:
            if base is None or abs(w[3] - base) <= tolerance * height:
                row.append(w)
                if base is None:
                    base = w[3]
            else:
                rows.append(row)
                row, base = [w], w[3]
        if row:
            rows.append(row)
        for row in rows:
            row.sort(key=lambda w: w[0])
            seg = [row[0][4]]
            for a, b in zip(row, row[1:]):
                if b[0] - a[2] > gap_factor * height:
                    out.append(" ".join(seg))
                    seg = []
                seg.append(b[4])
            out.append(" ".join(seg))
    return out


def article_sequence_score(text: str) -> int:
    """Длина самой длинной возрастающей последовательности номеров статей в порядке текста."""
    from .builder import segment_hebrew_articles
    tails: List[int] = []
    for a in segment_hebrew_articles(text):
        label = a.get("label", "")
        if not label.startswith("סעיף "):
            continue
        try:
            n = int(label.split()[1])
        except (IndexError, ValueError):
            continue
        i = bisect.bisect_left(tails, n)
        if i == len(tails):
            tails.append(n)
        else:
            tails[i] = n
    return len(tails)


def layout_text(pages: List[dict]) -> Tuple[str, dict]:
    """Текст с лучшим порогом колонок; при равенстве — меньший порог (меньше разрывов строк)."""
    best = None
    scores = {}
    for factor in GAP_FACTORS:
        text = "\n".join(lines_from_words(pages, factor))
        score = article_sequence_score(text)
        scores[str(factor)] = score
        if best is None or score > best[0]:
            best = (score, factor, text)
    if best is None:
        return "", {"gap_factor": None, "scores": scores}
    return best[2], {"gap_factor": best[1], "article_sequence": best[0], "scores": scores}


def extract_pymupdf(path: str) -> Tuple[str, str]:
    """Текст PDF с лучшей раскладкой (вызывать внутри изолированной среды)."""
    text, _info = layout_text(pdf_words(path))
    return text, EXTRACTOR


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class CachedExtractor:
    """Кеш извлечённого текста по SHA-256 файла: пересборка корпуса не разбирает PDF заново."""

    def __init__(self, inner: Callable[[str], Tuple[str, str]], cache_dir: Optional[str] = None):
        self.inner = inner
        self.cache_dir = cache_dir
        self._memory: Dict[str, Tuple[str, str]] = {}

    def __call__(self, path: str) -> Tuple[str, str]:
        digest = sha256_file(path)
        hit = self._memory.get(digest)
        if hit is None and self.cache_dir:
            try:
                with open(os.path.join(self.cache_dir, digest + ".json"), encoding="utf-8") as f:
                    rec = json.load(f)
                hit = (str(rec["text"]), str(rec["extractor"]))
            except (OSError, ValueError, KeyError, TypeError):
                hit = None
        if hit is None:
            hit = self.inner(path)
            if self.cache_dir:
                os.makedirs(self.cache_dir, exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=self.cache_dir)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"sha256": digest, "text": hit[0], "extractor": hit[1]}, f, ensure_ascii=False)
                os.replace(tmp, os.path.join(self.cache_dir, digest + ".json"))
        self._memory[digest] = hit
        return hit
