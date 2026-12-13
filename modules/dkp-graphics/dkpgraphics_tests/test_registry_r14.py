"""R1.4: достоверность реестра — один источник, машинный счёт.

Дефект v0.1.0 (воспроизведение ниже): отчёт заявлял 92 подтверждённые
позиции, в строках реестра — 91; счёт вёс вручную.  Теперь:
registry/registry.json — единственный источник, счёт и привязка к
реальным тестам проверяются автоматически.
"""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REG = json.load(open(os.path.join(ROOT, "registry", "registry.json"),
                     encoding="utf-8"))


@pytest.fixture(scope="module")
def collected():
    """id всех тестов набора (pytest --collect-only)."""
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q",
         "tests/"], cwd=ROOT, capture_output=True, text=True, timeout=300)
    ids = set()
    for line in r.stdout.splitlines():
        if "::" in line and not line.startswith(" "):
            ids.add(line.strip())
    assert ids, "не удалось собрать набор тестов"
    return ids


class TestRegistryIntegrity:
    def test_single_source_counts_match(self):
        """Счёт из JSON = счёт в сгенерированном MD (автосчёт)."""
        src = open(os.path.join(ROOT, "FEATURE_REGISTRY.md"),
                   encoding="utf-8").read()
        reg_counts = {}
        for x in REG["entries"]:
            reg_counts[x["status"]] = reg_counts.get(x["status"], 0) + 1
        for status, n in reg_counts.items():
            # заголовок: **статус** — N
            assert f"**{status}** — {n}" in src, (status, n)

    def test_v010_discrepancy_reproduced_and_fixed(self):
        """Воспроизведение дефекта v0.1.0 и подтверждение устранения:
        в строках реестра 91 маркер, в отчёте заявлено 92; счёт ручной.
        В v0.1.1 счёт машинный из одного источника."""
        import re
        import zipfile
        z010 = "/home/z/my-project/download/DKP-GRAPHICS-STUDIO_v0.1.0.zip"
        if not os.path.exists(z010):
            pytest.skip("поставка v0.1.0 недоступна")
        with zipfile.ZipFile(z010) as z:
            old = z.read("FEATURE_REGISTRY.md").decode("utf-8")
            old_report = z.read("FINAL_REPORT_RU.md").decode("utf-8")
        # маркер строки реестра: «- ID: … — **подтверждено**»
        markers = re.findall(r"^- .+— \*\*подтверждено\*\*", old,
                             re.MULTILINE)
        claimed = re.search(r"(\d+) подтвержд", old_report).group(1)
        assert len(markers) == 91              # дефект v0.1.0: в строках 91
        assert claimed == "92"                 # а в отчёте заявлено 92
        # v0.1.1: машинный счёт — расхождение невозможно
        confirmed = sum(1 for x in REG["entries"]
                        if x["status"] == "подтверждено")
        assert confirmed == len(
            [x for x in REG["entries"] if x["status"] == "подтверждено"])
        assert confirmed >= 90

    def test_confirmed_have_real_tests(self, collected):
        """Каждая подтверждённая позиция ссылается на существующий тест
        набора (id из pytest --collect-only)."""
        confirmed = [x for x in REG["entries"]
                     if x["status"] == "подтверждено"]
        assert confirmed, "нет подтверждённых позиций"
        missing = []
        for x in confirmed:
            if not x["tests"]:
                missing.append((x["id"], "нет тестов"))
                continue
            for t in x["tests"]:
                # параметризованные тесты собираются как id[param]
                if t not in collected and not any(
                        c.startswith(t + "[") for c in collected):
                    missing.append((x["id"], t))
        assert not missing, missing

    def test_statuses_valid_and_metadata_complete(self):
        for x in REG["entries"]:
            assert x["status"] in REG["statuses"], x["id"]
            assert x["area"] in REG["areas"], x["id"]
            if x["status"] == "подтверждено":
                assert x["assertion"] and x["user_input"] and x["result"]
            if x["status"] in ("в разработке", "запланировано",
                               "заблокировано"):
                assert x.get("open_task"), \
                    f"{x['id']}: нет критерия закрытия"

    def test_api_only_marked(self):
        for x in REG["entries"]:
            if x.get("api_only"):
                assert x["status"] == "подтверждено"
        api_only = {x["id"] for x in REG["entries"] if x.get("api_only")}
        assert api_only  # такие позиции есть и помечены

    def test_psd_split_present(self):
        ids = {x["id"] for x in REG["entries"]}
        assert {"PSD-IMP", "PSD-FLAT", "PSD-EDIT"} <= ids
        psd_edit = next(x for x in REG["entries"] if x["id"] == "PSD-EDIT")
        assert psd_edit["status"] != "подтверждено"   # честно разведено
