# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Окружение тестов DKP Court в DKP OS.

* **Изоляция.** DKP Court — исходная реализация поставщика (Z.ai), до приёмки её код и тесты выполняются
  только в изолированной среде (S-26). Набор запускает ``tests/test_court_module.py`` через
  Sandbox Manager и ставит ``DKP_COURT_TESTS_ISOLATED=1``; прямой запуск pytest без неё отклоняется.
  Переменная — защита от случайного запуска, а не граница безопасности.
* **Корпус** — не из кода модуля: собранный каталог из ``DKP_COURT_CORPUS`` (``tools/court_corpus.py
  prepare``). Тесты, которым нужен корпус, помечены ``court_corpus``; без корпуса они падают с указанием,
  как его получить (пропуск не считается успехом).
* **PDF** разбираются в процессе тестов (он уже изолирован), результат кешируется по SHA-256 на время прогона.
"""
from __future__ import annotations

import os

ISOLATED_ENV = "DKP_COURT_TESTS_ISOLATED"
HINT = ("нет корпуса законодательства DKP Court: выполните "
        "`python tools/court_corpus.py prepare` или задайте DKP_COURT_CORPUS")
NOT_ISOLATED = ("тесты DKP Court выполняются только в изолированной среде: "
                "python -m pytest tests/test_court_module.py")

# Тесты, проверяющие содержание корпуса (реестр, тексты законов, протоколы). Остальные тесты Court от
# корпуса не зависят; список сверен прогоном без данных (2026-12-08).
CORPUS_TESTS = {
    "test_agents_fsm_court.py::TestAgents::test_auditor_blocks_nonexistent_citation",
    "test_article_verifier.py::TestAppIntegration::test_s59_67_all_found",
    "test_article_verifier.py::TestAppIntegration::test_verify_citation_endpoint",
    "test_article_verifier.py::TestFalseCitations::test_fabricated_article_in_real_law",
    "test_article_verifier.py::TestPositiveLadder::test_document_found_only_without_article",
    "test_article_verifier.py::TestPositiveLadder::test_edition_correct_passes",
    "test_article_verifier.py::TestPositiveLadder::test_full_ladder",
    "test_article_verifier.py::TestPositiveLadder::test_relevance_check",
    "test_article_verifier.py::TestPositiveLadder::test_temporally_applicable",
    "test_article_verifier.py::TestPositiveLadder::test_wrong_edition_rejected",
    "test_article_verifier.py::TestQuoteVerification::test_wrong_quote_rejected",
    "test_corpus.py::TestCorpusSeeded::test_cancelled_law_marked",
    "test_corpus.py::TestCorpusSeeded::test_exact_reference_resolution",
    "test_corpus.py::TestCorpusSeeded::test_fts_search_hebrew",
    "test_corpus.py::TestCorpusSeeded::test_full_text_law_present_with_articles",
    "test_corpus.py::TestCorpusSeeded::test_laws_have_validity",
    "test_corpus.py::TestCorpusSeeded::test_protocols_verified_against_sha256sums",
    "test_corpus.py::TestCorpusSeeded::test_register_loaded",
    "test_corpus.py::TestCorpusSeeded::test_temporal_applicability",
    "test_corpus.py::TestCorpusSeeded::test_verified_facts_ingested",
    "test_corpus.py::TestGraph::test_graph_built",
    "test_coverage.py::TestCoverageMetrics::test_independent_counts",
    "test_integration.py::test_acceptance_criteria_1_to_16",
    "test_red_team.py::TestAdversarialScenarios::test_14_sql_injection_in_search",
    "test_red_team.py::TestAdversarialScenarios::test_7_normative_document_substitution_blocked",
    "test_red_team.py::TestAdversarialScenarios::test_8_outdated_law_flagged_not_used_as_current",
    "test_security.py::TestOutdatedLawAndFabrications::test_cancelled_law_never_presented_as_current",
}


def isolated() -> bool:
    return os.environ.get(ISOLATED_ENV) == "1"


def corpus_dir() -> str | None:
    path = os.environ.get("DKP_COURT_CORPUS", "")
    return path if path and os.path.isdir(os.path.join(path, "register")) else None


def short_id(nodeid: str) -> str:
    return nodeid.replace("\\", "/").rsplit("dkp_court_tests/", 1)[-1]


def pdf_extractor():
    """Извлекатель PDF прогона: PyMuPDF с восстановлением раскладки, кеш по SHA-256."""
    from dkp_court.corpus.pdf_layout import CachedExtractor, extract_pymupdf
    return CachedExtractor(extract_pymupdf)        # одинаково на всех платформах (без pdftotext)
