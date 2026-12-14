# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Реестр функций Graphics Studio (R1.4 поставщика -> DKP OS GS-10): один источник, машинный счёт,
подтверждение — только ссылкой на существующий тест DKP OS (модуль или интеграция с оболочкой).

DKP OS: проверка «отчёт поставщика v0.1.0 заявлял 92 позиции при 91 в строках» удалена — это история отчётности
поставщика, архив v0.1.0 в репозиторий не входит; счёт из одного источника проверяет test_single_source_counts_match."""
import json
import os
import subprocess
import sys

import pytest

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(MODULE))
REG = json.load(open(os.path.join(MODULE, "registry", "registry.json"), encoding="utf-8"))


@pytest.fixture(scope="module")
def collected():
    """id тестов: модуль (dkpgraphics_tests/…) и интеграция с оболочкой (tests/test_graphics_studio.py)."""
    r = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                        "modules/dkp-graphics/dkpgraphics_tests", "tests/test_graphics_studio.py"],
                       cwd=REPO, capture_output=True, text=True, encoding="utf-8", timeout=300)
    ids = set()
    for line in r.stdout.splitlines():
        if "::" in line and not line.startswith(" "):
            t = line.strip().replace("\\", "/")
            if t.startswith("modules/dkp-graphics/"):
                t = t[len("modules/dkp-graphics/"):]
            ids.add(t)
    assert ids, "не удалось собрать набор тестов: " + r.stdout[-500:] + r.stderr[-500:]
    return ids


class TestRegistryIntegrity:
    def test_single_source_counts_match(self):
        """Счёт из JSON = счёт в сгенерированном MD (автосчёт)."""
        src = open(os.path.join(MODULE, "FEATURE_REGISTRY.md"), encoding="utf-8").read()
        counts = {}
        for x in REG["entries"]:
            counts[x["status"]] = counts.get(x["status"], 0) + 1
        for status, n in counts.items():
            assert f"**{status}** — {n}" in src, (status, n)

    def test_confirmed_have_real_tests(self, collected):
        """Каждая подтверждённая позиция ссылается на существующий тест (id из pytest --collect-only)."""
        confirmed = [x for x in REG["entries"] if x["status"] == "подтверждено"]
        assert confirmed
        missing = []
        for x in confirmed:
            if not x["tests"]:
                missing.append((x["id"], "нет тестов"))
            for t in x["tests"]:
                if t not in collected and not any(c.startswith(t + "[") for c in collected):
                    missing.append((x["id"], t))
        assert not missing, missing

    def test_statuses_valid_and_metadata_complete(self):
        for x in REG["entries"]:
            assert x["status"] in REG["statuses"], x["id"]
            assert x["area"] in REG["areas"], x["id"]
            if x["status"] == "подтверждено":
                assert x["assertion"] and x["user_input"] and x["result"]
            if x["status"] in ("в разработке", "запланировано", "заблокировано"):
                assert x.get("open_task"), f"{x['id']}: нет критерия закрытия"

    def test_api_only_marked(self):
        for x in REG["entries"]:
            if x.get("api_only"):
                assert x["status"] == "подтверждено"
        assert {x["id"] for x in REG["entries"] if x.get("api_only")}

    def test_psd_layered_confirmed_and_core_present(self):
        ids = {x["id"]: x for x in REG["entries"]}
        assert {"PSD-IMP", "PSD-FLAT", "PSD-EDIT"} <= set(ids)
        assert ids["PSD-EDIT"]["status"] == "подтверждено"          # послойная запись проверена (DKP OS)
        assert {"CORE-TILE", "CORE-NOPICKLE", "CORE-UNTRUSTED", "CORE-ISOLATED", "CORE-RECOVERY"} <= set(ids)
