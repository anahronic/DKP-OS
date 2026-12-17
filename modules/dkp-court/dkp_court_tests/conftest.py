# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dkp_court_tests import _dkp_os  # noqa: E402

# DKP OS: refuse before any supplier code is imported (see _dkp_os)
if not _dkp_os.isolated():
    pytest.exit(_dkp_os.NOT_ISOLATED, returncode=4)

from dkp_court.api.app import CourtApp  # noqa: E402
from dkp_court.corpus import builder as _builder  # noqa: E402

# DKP OS: supplier code and tests run only in the isolated sandbox
# (tests/test_court_module.py); the corpus comes from the legal
# data store, not from the module, and every CourtApp of the run (fixtures
# of other files too) seeds from it.
_CORPUS = _dkp_os.corpus_dir()
_builder.DEFAULT_PDF_EXTRACTOR = _dkp_os.pdf_extractor()


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "court_corpus: needs the legal corpus (tools/court_corpus.py prepare)")


def pytest_collection_modifyitems(config, items):
    for item in items:
        if _dkp_os.short_id(item.nodeid) in _dkp_os.CORPUS_TESTS:
            item.add_marker(pytest.mark.court_corpus)


@pytest.fixture(autouse=True)
def _court_corpus_required(request):
    if request.node.get_closest_marker("court_corpus") and not _CORPUS:
        pytest.fail(_dkp_os.HINT, pytrace=False)


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    """One shared CourtApp in local research mode (single local principal;
    the same authorisation path as server mode, per ТЗ-002 §11)."""
    tmp = tmp_path_factory.mktemp("dkp-app")
    return CourtApp(data_dir=str(tmp), build_corpus=True, local_mode=True,
                    corpus_source=_CORPUS)


@pytest.fixture(scope="session")
def case_id(app):
    r = app.create_case(None, "עבודה שלא שולמה",
        "עבדתי אצל הנתבע שבועיים. התחייב לשלם 6000 שקלים ולא שילם. יש חוזה בכתב "
        "והודעות. תאריך: 2026-05-01.")
    return r["case_id"]
