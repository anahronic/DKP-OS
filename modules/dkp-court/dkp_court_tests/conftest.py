import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dkp_court.api.app import CourtApp  # noqa: E402


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    """One shared CourtApp in local research mode (single local principal;
    the same authorisation path as server mode, per ТЗ-002 §11)."""
    tmp = tmp_path_factory.mktemp("dkp-app")
    return CourtApp(data_dir=str(tmp), build_corpus=True, local_mode=True)


@pytest.fixture(scope="session")
def case_id(app):
    r = app.create_case(None, "עבודה שלא שולמה",
        "עבדתי אצל הנתבע שבועיים. התחייב לשלם 6000 שקלים ולא שילם. יש חוזה בכתב "
        "והודעות. תאריך: 2026-05-01.")
    return r["case_id"]
