# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Корпус законодательства DKP Court для разработки, тестов и CI (S-26: данные — отдельно от кода).

    python tools/court_corpus.py prepare [--dest DIR] [--max-age-days N] [--offline]
    python tools/court_corpus.py status  [--dest DIR]

``prepare`` (запуск команды разработчиком — согласие на загрузку):

* реестр законов — из официального Knesset ODATA, протоколы DKP — из ``anahronic/World`` на закреплённом
  коммите с проверкой ``SHA256SUMS.txt``. Данные получаются заново, если активной версии нет или она старше
  ``--max-age-days``. Если сеть недоступна, но прежняя проверенная версия есть, используется она (с
  предупреждением);
* тексты законов — локальный импорт тестовых PDF модуля с закреплёнными контрольными суммами;
* сборка: активные версии проверяются и раскладываются в ``DIR/corpus`` с ``provenance.json``.

По умолчанию ``DIR`` — ``.court-data`` в корне репозитория (каталог не отслеживается Git). Тесты Court
берут корпус из ``DKP_COURT_CORPUS`` или из ``.court-data/corpus``.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "modules" / "dkp-court"
FIXTURES = MODULE / "dkp_court_tests" / "fixtures" / "statutes"
DEFAULT_DEST = ROOT / ".court-data"
NETWORK_SOURCES = ("knesset-register", "dkp-protocols")
FIXTURE_SHA256 = {
    "courts_law_1984__ilid_2000140.pdf": "11cd4d14bfe665527e39a6e6be0b5ac5ca84df84286d7f73679723a7a0d460e8",
    "evidence_ordinance__ilid_2000920.pdf": "7d555db36394883773560c54e2fc33a15465779946e1b8920f303823ed9edb37",
}


def _store(dest: Path):
    if str(MODULE) not in sys.path:
        sys.path.insert(0, str(MODULE))
    from dkp_court.corpus.acquisition import LegalDataStore
    return LegalDataStore(str(dest / "legal_data"), actor="tools/court_corpus.py")


def _age_days(created_at: str) -> float:
    try:
        t = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return float("inf")
    return (datetime.now(timezone.utc) - t).total_seconds() / 86400


def fixture_files() -> list:
    found = {p.name: p for p in FIXTURES.glob("*.pdf")}
    if set(found) != set(FIXTURE_SHA256):
        raise SystemExit(f"набор тестовых текстов законов не совпадает с закреплённым: {sorted(found)}")
    for name, digest in FIXTURE_SHA256.items():
        if hashlib.sha256(found[name].read_bytes()).hexdigest() != digest:
            raise SystemExit(f"контрольная сумма тестового текста закона не совпала: {name}")
    return [found[n] for n in sorted(found)]


def prepare(dest: Path, max_age_days: float, offline: bool) -> int:
    store = _store(dest)
    from dkp_court.corpus.acquisition import AcquisitionError
    for sid in NETWORK_SOURCES:
        act = store.active(sid)
        fresh = act is not None and _age_days(act.get("created_at", "")) <= max_age_days
        if fresh:
            print(f"{sid}: версия {act['version']} ({act['created_at']})")
            continue
        if offline:
            if act is None:
                print(f"ОТКАЗ: {sid}: данных нет, а загрузка запрещена (--offline)")
                return 1
            print(f"{sid}: версия {act['version']} старше {max_age_days} дн., обновление пропущено (--offline)")
            continue
        src = store.source(sid)
        print(f"{sid}: загрузка — {src.publisher}; условия: {src.terms_url}; лицензия: {src.license}")
        try:
            m = store.acquire(sid, consent=True, progress=lambda s: print("  ", s, flush=True))
            print(f"{sid}: новая версия {m['version']}, файлов {len(m['files'])}")
        except (AcquisitionError, OSError) as e:
            if act is None:
                print(f"ОТКАЗ: {sid}: {type(e).__name__}: {e}")
                return 1
            print(f"ПРЕДУПРЕЖДЕНИЕ: {sid}: обновление не удалось ({type(e).__name__}: {e}); "
                  f"используется проверенная версия {act['version']}")
    files = fixture_files()
    act = store.active("knesset-texts")
    have = {k: v["sha256"] for k, v in (act or {}).get("files", {}).items()}
    if have != FIXTURE_SHA256:
        m = store.import_local("knesset-texts", [str(p) for p in files],
                               note="тестовые тексты законов DKP OS (dkp_court_tests/fixtures/statutes)")
        print(f"knesset-texts: импорт, версия {m['version']}")
    else:
        print(f"knesset-texts: версия {act['version']}")
    res = store.assemble(str(dest / "corpus"))
    print("корпус:", res["corpus_dir"], res["sources"])
    return 0


def status(dest: Path) -> int:
    store = _store(dest)
    for s in store.status():
        print(f"{s['id']:18} {s['active'] or 'нет данных':26} файлов {s['files']:4}  получено {s['obtained_at'] or '-'}")
    check = store.verify()
    print("целостность:", "в порядке" if check["ok"] else check["sources"])
    return 0 if check["ok"] else 1


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    p.add_argument("--max-age-days", type=float, default=7.0)
    p.add_argument("--offline", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    a = ap.parse_args(argv)
    dest = a.dest.resolve()
    if a.cmd == "prepare":
        return prepare(dest, a.max_age_days, a.offline)
    return status(dest)


if __name__ == "__main__":
    raise SystemExit(main())
