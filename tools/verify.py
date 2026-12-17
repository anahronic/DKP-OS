# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Целостность проверки и публикации (DKP-INFRA-005; у координатора — DKP-INFRA-001).

Правила:
1. Успех прогона определяется не последней строкой вывода. Прогон успешен, только если код
   завершения pytest равен 0, в отчёте JUnit нет failures и errors, а в итоге нет xpassed
   (неожиданных успехов) и есть хотя бы один прошедший тест. Пропуски перечисляются: для
   стабильной ветки они недопустимы.
2. Результат записывается для КОНКРЕТНОГО коммита (``.git/dkp-verify/<sha>.json``), и только если
   отслеживаемые файлы не изменены — иначе проверялось не то, что будет опубликовано.
3. Публикация (``publish``) отправляет только проверенный коммит. После ``git push`` проверяются код
   завершения и удалённая ссылка (``git ls-remote``) — она должна совпасть с отправленным SHA.
4. Стабильная ветка ``main`` принимает только коммит с полной проверкой без пропусков, с успешным CI
   на GitHub и с файлом приёмки (``--acceptance``, отметка «ACCEPTED»): в ``main`` — только изменения,
   прошедшие приёмку (ADR-0011, решение основателя 2026-12-01). Ветки разработки (``phase-*``)
   принимают экспериментальные коммиты с предупреждением.
7. Локальный хук — не единственная защита ``main``: правила для сервера лежат в ``.github/rulesets/``
   (импортирует владелец репозитория), ``verify.py protection`` проверяет их наличие по публичному API.
5. Стабильный тег ``vX.Y.Z`` — только при наличии файла приёмки в коммите (ADR-0011). Кандидаты
   ``vX.Y.Z-rc.N`` — после полной проверки.
6. pre-push hook (``.githooks/pre-push``) не даёт обойти инструмент: прямой push в ``main``, стабильные
   теги без приёмки, удаление ``main`` и тегов, а также non-fast-forward (force push) блокируются.

    python tools/verify.py tests [--scope full|ci|fast] [--junit FILE] [--allow-skips]
    python tools/verify.py publish --branch phase-1-foundation
    python tools/verify.py release-tag --tag v1.5.0-rc.1 [--acceptance docs/reviews/…/ACCEPTANCE.md]
    python tools/verify.py install-hooks
    python tools/verify.py protection [--branch main]   серверная защита на GitHub (сеть)
Глобальная опция ``--root DIR`` — корень репозитория (для тестов инструмента).
Только стандартная библиотека.
"""
import argparse
import datetime
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STABLE_BRANCH = "main"
ZERO = "0" * 40
SCOPES = {"full": [], "ci": ["-m", "not network"], "fast": ["-m", "not slow and not network"]}
SUMMARY_RX = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected)")
STABLE_TAG = re.compile(r"^v\d+\.\d+\.\d+$")
RC_TAG = re.compile(r"^v\d+\.\d+\.\d+-rc\.\d+$")
PLATFORM_SKIP = "PLATFORM:"  # причина пропуска «нет возможности ОС»; не блокирует, но видна в отчёте


class Fail(Exception):
    pass


# ------------------------------------------------------------------ git
def git(root, *args, check=True, env=None):
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    if check and r.returncode != 0:
        raise Fail(f"git {' '.join(args)} → код {r.returncode}: {r.stderr.strip()}")
    return r


def head_sha(root):
    return git(root, "rev-parse", "HEAD").stdout.strip()


def tracked_clean(root):
    return git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip() == ""


def git_dir(root):
    d = Path(git(root, "rev-parse", "--git-dir").stdout.strip())
    return d if d.is_absolute() else Path(root) / d


def record_path(root, sha):
    return git_dir(root) / "dkp-verify" / f"{sha}.json"


def load_record(root, sha):
    p = record_path(root, sha)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


# ------------------------------------------------------------------ анализ прогона
FINAL_RX = re.compile(r"\bin \d+(?:\.\d+)?s\b")   # итоговая строка pytest: «… passed … in 12.3s»


def parse_summary(output: str) -> dict:
    counts = {k: 0 for k in ("passed", "failed", "errors", "skipped", "xfailed", "xpassed", "deselected")}
    lines = [l for l in output.splitlines() if l.strip()]
    # после итоговой строки при завершении процесса могут печататься сообщения фоновых потоков подсистем —
    # итог ищется по форме строки (счётчики и время), а не только среди последних строк
    candidates = [l for l in reversed(lines[-80:]) if FINAL_RX.search(l)] + list(reversed(lines[-5:]))
    for line in candidates:
        found = SUMMARY_RX.findall(line)
        if found:
            for n, kind in found:
                counts["errors" if kind.startswith("error") else kind] = int(n)
            break
    return counts


def parse_junit(path: Path) -> dict:
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    out = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "skip_reasons": [], "platform_skips": []}
    for s in suites:
        for k in ("tests", "failures", "errors", "skipped"):
            out[k] += int(s.get(k, 0))
    for case in root.iter("testcase"):
        for sk in case.findall("skipped"):
            if not (sk.get("type") or "").endswith("xfail"):
                reason = f"{case.get('classname')}::{case.get('name')}: {sk.get('message')}"
                # пропуск из-за возможностей ОС (например, символические ссылки в Windows без прав
                # разработчика) записывается отдельно: тест выполняется на другой платформе CI
                key = "platform_skips" if PLATFORM_SKIP in (sk.get("message") or "") else "skip_reasons"
                out[key].append(reason)
    return out


def verdict(rc: int, summary: dict, junit: dict, allow_skips: bool) -> list[str]:
    """Пустой список — прогон успешен; иначе причины провала."""
    problems = []
    if rc != 0:
        problems.append(f"код завершения pytest {rc}")
    if summary["failed"] or junit["failures"]:
        problems.append(f"провалено тестов: {max(summary['failed'], junit['failures'])}")
    if summary["errors"] or junit["errors"]:
        problems.append(f"ошибок: {max(summary['errors'], junit['errors'])}")
    if summary["xpassed"]:
        problems.append(f"неожиданных успехов (xpassed): {summary['xpassed']}")
    if summary["passed"] == 0:
        problems.append("ни одного прошедшего теста")
    if junit["skip_reasons"] and not allow_skips:
        problems.append(f"пропущено тестов: {len(junit['skip_reasons'])} (пропуск не является успехом)")
    return problems


def run_tests(root, scope, junit_out=None, allow_skips=False, extra=()):
    root = Path(root)
    tmpdir = None if junit_out else tempfile.mkdtemp(prefix="dkp-verify-")
    junit = Path(junit_out) if junit_out else Path(tmpdir) / "junit.xml"
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rfEX", f"--junitxml={junit}",
           *SCOPES[scope], *extra]
    clean_before, sha = tracked_clean(root), head_sha(root)
    r = subprocess.run(cmd, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    output = r.stdout + r.stderr
    summary = parse_summary(output)
    jr = parse_junit(junit) if junit.exists() else {"tests": 0, "failures": 0, "errors": 1, "skipped": 0,
                                                     "skip_reasons": [], "missing": True}
    if tmpdir is not None:   # временный отчёт JUnit больше не нужен (не копить каталоги во временной папке)
        shutil.rmtree(tmpdir, ignore_errors=True)
    problems = verdict(r.returncode, summary, jr, allow_skips)
    if jr.get("missing"):
        problems.append("нет отчёта JUnit")
    clean = clean_before and tracked_clean(root) and head_sha(root) == sha
    rec = {"sha": sha, "scope": scope, "ok": not problems, "problems": problems, "clean": clean,
           "returncode": r.returncode, "summary": summary,
           "junit": {k: v for k, v in jr.items() if k not in ("skip_reasons", "platform_skips")},
           "skips": jr["skip_reasons"], "platform_skips": jr.get("platform_skips", []), "python": platform.python_version(), "platform": platform.platform(),
           "date": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    if clean:
        p = record_path(root, sha)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    return rec, output


# ------------------------------------------------------------------ CI на GitHub
def github_slug(root):
    url = git(root, "remote", "get-url", "origin", check=False).stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", url)
    return m.group(1) if m else None


def ci_conclusion(slug, sha):
    req = urllib.request.Request(f"https://api.github.com/repos/{slug}/actions/runs?head_sha={sha}&per_page=20",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "dkp-verify"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        runs = json.load(resp).get("workflow_runs", [])
    runs = [r for r in runs if r.get("name") == "tests"]
    if not runs:
        return "missing"
    r = runs[0]
    return r.get("conclusion") or r.get("status") or "unknown"


# ------------------------------------------------------------------ публикация
def check_publishable(root, branch, sha, require_ci):
    rec = load_record(root, sha)
    if rec is None or not rec.get("clean"):
        raise Fail(f"нет проверки для {sha[:10]} (python tools/verify.py tests) — коммит не проверен")
    if not rec["ok"]:
        raise Fail(f"проверка {sha[:10]} не пройдена: {'; '.join(rec['problems'])}")
    if branch == STABLE_BRANCH:
        if rec["scope"] != "full" or rec["skips"]:
            raise Fail("в стабильную ветку — только полная проверка (--scope full) без пропусков")
        if require_ci:
            slug = github_slug(root)
            if not slug:
                raise Fail("не удалось определить репозиторий GitHub для проверки CI")
            try:
                c = ci_conclusion(slug, sha)
            except OSError as e:
                raise Fail(f"не удалось проверить CI ({e}) — публикация в {branch} отклонена")
            if c != "success":
                raise Fail(f"CI для {sha[:10]}: {c} — публикация в {branch} отклонена")
    return rec


def scan_outgoing(root, remote, branch):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import secret_scan
    finally:
        sys.path.pop(0)
    base = git(root, "rev-parse", "--verify", "-q", f"refs/remotes/{remote}/{branch}", check=False).stdout.strip()
    if base:
        names = git(root, "diff", "--name-only", "--diff-filter=AMR", f"{base}..HEAD").stdout.split("\n")
    else:
        names = git(root, "ls-files").stdout.split("\n")
    found = []
    for n in filter(None, names):
        r = subprocess.run(["git", "show", f"HEAD:{n}"], cwd=root, capture_output=True)
        if r.returncode == 0:
            found += secret_scan.scan_bytes(r.stdout, n)
    if found:
        raise Fail("в публикуемых файлах найдены возможные секреты или личные данные: "
                   + "; ".join(f"{n}:{l} {k}" for n, l, k in found[:20]))


def push_verified(root, remote, ref, sha, env_extra):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", **env_extra)
    r = git(root, "push", remote, f"{sha}:{ref}", check=False, env=env)
    if r.returncode != 0:
        raise Fail(f"git push → код {r.returncode}: {r.stderr.strip()[-800:]}")
    remote_sha = git(root, "ls-remote", remote, ref, env=env).stdout.split("\t")[0].strip()
    if remote_sha != sha:
        raise Fail(f"после push удалённая ссылка {ref} = {remote_sha or '(нет)'}, ожидалось {sha}")
    return remote_sha


def cmd_tests(a):
    rec, output = run_tests(a.root, a.scope, a.junit, a.allow_skips)
    lines = output.strip().splitlines()
    crash = next((k for k, line in enumerate(lines) if line.startswith("Fatal Python error")), None)
    if crash is not None:
        # аварийное завершение процесса (например, SIGSEGV): верхние кадры стека указывают на тест,
        # а хвост вывода — только на сам pytest
        print("\n".join(lines[max(0, crash - 5):crash + 40]))
        print("…")
    print("\n".join(lines[-25:]))
    print("-" * 70)
    print(f"коммит {rec['sha'][:10]} · область {rec['scope']} · рабочая копия {'чистая' if rec['clean'] else 'ИЗМЕНЕНА — запись не сохранена'}")
    for s in rec["skips"]:
        print("  пропуск:", s)
    for s in rec.get("platform_skips", []):
        print("  пропуск (возможности ОС, проверяется на другой платформе CI):", s)
    if rec["ok"]:
        print("ИТОГ: ПРОВЕРКА ПРОЙДЕНА")
        return 0
    print("ИТОГ: ПРОВЕРКА НЕ ПРОЙДЕНА —", "; ".join(rec["problems"]))
    return 1


def check_acceptance(root, path, required_word):
    """Файл приёмки должен входить в публикуемый коммит и содержать нужную отметку."""
    if not path:
        return False
    shown = git(root, "show", f"HEAD:{path}", check=False)
    return shown.returncode == 0 and required_word in shown.stdout


# ------------------------------------------------------------------ серверная защита (GitHub)
def fetch_json(url):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "dkp-verify"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def server_protection(slug, branch=STABLE_BRANCH, fetch=None):
    """Состояние защиты ветки на GitHub по публичному API (без авторизации):
    {"protected": bool, "rules": [типы правил наборов]}. Настройки защиты читает только администратор,
    поэтому видно лишь факт защиты и действующие правила наборов (rulesets)."""
    fetch = fetch or fetch_json
    b = fetch(f"https://api.github.com/repos/{slug}/branches/{branch}")
    rules = fetch(f"https://api.github.com/repos/{slug}/rules/branches/{branch}")
    return {"protected": bool(b.get("protected")), "rules": sorted({r.get("type") for r in rules or []})}


REQUIRED_SERVER_RULES = {"deletion", "non_fast_forward", "pull_request", "required_status_checks"}


def protection_problems(state):
    missing = REQUIRED_SERVER_RULES - set(state["rules"])
    if not state["protected"] and not state["rules"]:
        return ["защита ветки на GitHub не настроена (правила — .github/rulesets/, DKP-INFRA-003)"]
    return [f"на GitHub нет правил: {', '.join(sorted(missing))}"] if missing else []


def cmd_protection(a):
    slug = github_slug(a.root)
    if not slug:
        raise Fail("удалённый репозиторий не на GitHub")
    state = server_protection(slug, a.branch)
    print(f"{slug}:{a.branch} protected={state['protected']} rules={state['rules'] or '—'}")
    problems = protection_problems(state)
    for p in problems:
        print("ВНИМАНИЕ:", p)
    print("ИТОГ:", "серверная защита настроена" if not problems else "только локальная защита (pre-push hook)")
    return 1 if problems else 0


def cmd_publish(a):
    root = Path(a.root)
    if not tracked_clean(root):
        raise Fail("есть незакоммиченные изменения отслеживаемых файлов")
    sha = head_sha(root)
    require_ci = a.branch == STABLE_BRANCH and not a.no_ci_check
    if a.no_ci_check and github_slug(root):
        raise Fail("--no-ci-check недопустим для репозитория на GitHub")
    if a.branch == STABLE_BRANCH and not check_acceptance(root, a.acceptance, "ACCEPTED"):
        raise Fail(f"в {STABLE_BRANCH} — только изменения, прошедшие приёмку (решение основателя 2026-12-01, "
                   "ADR-0011): укажите --acceptance с файлом приёмки в коммите, содержащим «ACCEPTED»")
    rec = check_publishable(root, a.branch, sha, require_ci)
    if a.branch == STABLE_BRANCH and github_slug(root):
        try:
            for p in protection_problems(server_protection(github_slug(root))):
                print("предупреждение:", p)
        except OSError as e:
            print(f"предупреждение: не удалось проверить серверную защиту ({e})")
    if a.branch != STABLE_BRANCH and rec["skips"]:
        print("предупреждение: в проверке есть пропущенные тесты:", len(rec["skips"]))
    scan_outgoing(root, a.remote, a.branch)
    push_verified(root, a.remote, f"refs/heads/{a.branch}", sha, {"DKP_VERIFIED_PUSH": sha})
    print(f"ОПУБЛИКОВАНО: {a.remote}/{a.branch} = {sha} (проверено ls-remote)")
    return 0


def cmd_release_tag(a):
    root = Path(a.root)
    sha = head_sha(root)
    stable = bool(STABLE_TAG.match(a.tag))
    if not stable and not RC_TAG.match(a.tag):
        raise Fail("тег должен быть vX.Y.Z (стабильный) или vX.Y.Z-rc.N (кандидат)")
    rec = load_record(root, sha)
    if not (rec and rec.get("clean") and rec["ok"] and rec["scope"] == "full" and not rec["skips"]):
        raise Fail("для тега выпуска нужна успешная полная проверка этого коммита без пропусков")
    env = {}
    if stable:
        if not a.acceptance:
            raise Fail("стабильный тег — только после приёмки (ADR-0011): укажите --acceptance")
        shown = git(root, "show", f"HEAD:{a.acceptance}", check=False)
        if shown.returncode != 0 or a.tag not in shown.stdout:
            raise Fail(f"файл приёмки {a.acceptance} отсутствует в коммите или не упоминает {a.tag}")
        env["DKP_ACCEPTED_RELEASE"] = a.tag
    git(root, "tag", "-a", a.tag, "-m", f"{a.tag} (verified {sha[:10]})", sha)
    tag_obj = git(root, "rev-parse", f"refs/tags/{a.tag}").stdout.strip()
    push_verified(root, a.remote, f"refs/tags/{a.tag}", tag_obj, env)
    print(f"ТЕГ ОПУБЛИКОВАН: {a.tag} → {sha}")
    return 0


def cmd_install_hooks(a):
    git(a.root, "config", "core.hooksPath", ".githooks")
    print("core.hooksPath = .githooks")
    return 0


# ------------------------------------------------------------------ pre-push hook
def cmd_pre_push_hook(a):
    root = Path(a.root)
    problems = []
    for line in sys.stdin.read().splitlines():
        parts = line.split()
        if len(parts) != 4:
            continue
        local_ref, local_sha, remote_ref, remote_sha = parts
        if local_sha == ZERO:
            if remote_ref == f"refs/heads/{STABLE_BRANCH}" or remote_ref.startswith("refs/tags/"):
                problems.append(f"удаление {remote_ref} запрещено")
            continue
        if remote_ref.startswith("refs/heads/") and remote_sha != ZERO:
            anc = git(root, "merge-base", "--is-ancestor", remote_sha, local_sha, check=False)
            if anc.returncode != 0:
                problems.append(f"{remote_ref}: non-fast-forward (force push) запрещён")
        if remote_ref == f"refs/heads/{STABLE_BRANCH}":
            if os.environ.get("DKP_VERIFIED_PUSH") != local_sha:
                problems.append(f"push в {STABLE_BRANCH} — только через `python tools/verify.py publish --branch "
                                f"{STABLE_BRANCH}` для проверенного коммита")
        elif remote_ref.startswith("refs/tags/"):
            tag = remote_ref[len("refs/tags/"):]
            if STABLE_TAG.match(tag) and os.environ.get("DKP_ACCEPTED_RELEASE") != tag:
                problems.append(f"стабильный тег {tag} — только через `tools/verify.py release-tag` после приёмки (ADR-0011)")
        elif remote_ref.startswith("refs/heads/"):
            target = git(root, "rev-parse", f"{local_sha}^{{commit}}", check=False).stdout.strip() or local_sha
            rec = load_record(root, target)
            if not (rec and rec.get("ok") and rec.get("clean")):
                print(f"[dkp pre-push] предупреждение: {remote_ref} получает НЕПРОВЕРЕННЫЙ (экспериментальный) "
                      f"коммит {target[:10]}", file=sys.stderr)
    for p in problems:
        print(f"[dkp pre-push] ОТКЛОНЕНО: {p}", file=sys.stderr)
    return 1 if problems else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Проверка и публикация DKP OS (DKP-INFRA-005)")
    ap.add_argument("--root", default=str(ROOT))
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tests")
    t.add_argument("--scope", choices=sorted(SCOPES), default="full")
    t.add_argument("--junit")
    t.add_argument("--allow-skips", action="store_true")
    t.set_defaults(fn=cmd_tests)
    p = sub.add_parser("publish")
    p.add_argument("--branch", required=True)
    p.add_argument("--remote", default="origin")
    p.add_argument("--no-ci-check", action="store_true", help="только для репозиториев не на GitHub (тесты)")
    p.add_argument("--acceptance", help="файл приёмки в коммите (обязателен для main)")
    p.set_defaults(fn=cmd_publish)
    s = sub.add_parser("protection", help="проверить серверную защиту ветки на GitHub")
    s.add_argument("--branch", default=STABLE_BRANCH)
    s.set_defaults(fn=cmd_protection)
    r = sub.add_parser("release-tag")
    r.add_argument("--tag", required=True)
    r.add_argument("--acceptance")
    r.add_argument("--remote", default="origin")
    r.set_defaults(fn=cmd_release_tag)
    sub.add_parser("install-hooks").set_defaults(fn=cmd_install_hooks)
    h = sub.add_parser("pre-push-hook")
    h.add_argument("hook_args", nargs="*", help="имя и URL удалённого (передаёт git)")
    h.set_defaults(fn=cmd_pre_push_hook)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except Fail as e:
        print(f"ОТКАЗ: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    sys.exit(main())
