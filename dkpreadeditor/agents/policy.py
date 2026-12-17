# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Оценка риска действий агента (2I): опасные команды и выход за папку проекта.

Это не песочница: команды разбираются по известным шаблонам (bash, PowerShell, cmd), поэтому
оценка может пропустить замаскированную команду. Её задача — чтобы потенциально опасное действие
никогда не прошло без явного решения пользователя: такие запросы всегда показываются с
предупреждением, а правила «разрешать … в этом разговоре» на них не распространяются.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

_I = re.IGNORECASE
DANGEROUS = [
    (re.compile(r"\brm\b[^|;&\n]*\s-{1,2}[a-z]*r", _I), "удаляет файлы и папки рекурсивно"),
    (re.compile(r"\b(rmdir|rd)\b[^|;&\n]*\s/s\b", _I), "удаляет папку со всем содержимым"),
    (re.compile(r"\b(del|erase)\b[^|;&\n]*\s/[sq]\b", _I), "удаляет файлы без подтверждения"),
    (re.compile(r"\b(Remove-Item|ri|rm|del|rmdir)\b[^|;&\n]*-r(ecurse)?\b", _I), "удаляет файлы и папки рекурсивно"),
    (re.compile(r"\bfind\b[^|;&\n]*\s-delete\b", _I), "удаляет найденные файлы"),
    (re.compile(r"\bshred\b", _I), "безвозвратно стирает файлы"),
    (re.compile(r"\bgit\s+push\b[^|;&\n]*(\s--force\b|\s-f\b|\s--force-with-lease\b|\s--delete\b|\s--mirror\b|\s\+)", _I),
     "принудительно переписывает или удаляет ветки в удалённом репозитории"),
    (re.compile(r"\bgit\s+push\b", _I), "отправляет изменения в удалённый репозиторий"),
    (re.compile(r"\bgit\s+reset\b[^|;&\n]*--hard\b", _I), "отбрасывает незафиксированные изменения (git reset --hard)"),
    (re.compile(r"\bgit\s+clean\b[^|;&\n]*\s-[a-z]*[fdx]", _I), "удаляет неотслеживаемые файлы (git clean)"),
    (re.compile(r"\bgit\s+(checkout|restore)\b[^|;&\n]*\s(--\s+)?\.(\s|$)", _I), "отбрасывает изменения в рабочей копии"),
    (re.compile(r"\bgit\s+branch\b[^|;&\n]*\s-D\b"), "удаляет ветку без проверки слияния"),
    (re.compile(r"\bgit\s+(rebase|filter-branch|filter-repo)\b", _I), "переписывает историю Git"),
    (re.compile(r"\bgit\s+stash\s+(drop|clear)\b", _I), "удаляет отложенные изменения (stash)"),
    (re.compile(r"\bgit\s+(tag\s+-d|update-ref\s+-d|reflog\s+expire|gc\s+--prune)\b", _I), "удаляет объекты или ссылки Git"),
    (re.compile(r"\b(npm|pnpm|yarn)\s+publish\b|\btwine\s+upload\b|\bgh\s+(release|repo\s+delete|pr\s+merge)\b", _I),
     "публикует или сливает изменения во внешнем сервисе"),
    (re.compile(r"\b(pip3?|uv\s+pip|poetry|conda|npm|pnpm|yarn|choco|winget|apt(-get)?|brew|cargo|gem)\s+"
                r"(install|add|i|update|upgrade|uninstall|remove)\b", _I), "устанавливает или удаляет пакеты"),
    (re.compile(r"\b(curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^\n]*\|\s*(sh|bash|zsh|iex|"
                r"Invoke-Expression|python3?|pwsh|powershell)\b", _I), "скачивает и сразу выполняет код из сети"),
    (re.compile(r"\b(iex|Invoke-Expression)\b", _I), "выполняет произвольный код (Invoke-Expression)"),
    (re.compile(r"\bformat(\.com)?\s+[A-Za-z]:|\bmkfs(\.\w+)?\s|\b(diskpart|fdisk|parted)\b", _I),
     "форматирует или размечает диски"),
    (re.compile(r"\bdd\b[^|;&\n]*\bof=", _I), "записывает данные напрямую на устройство или в файл (dd)"),
    (re.compile(r"\b(shutdown|reboot|Restart-Computer|Stop-Computer)\b", _I), "выключает или перезагружает компьютер"),
    (re.compile(r"\breg(\.exe)?\s+(delete|add|import)\b|\bSet-ItemProperty\b[^\n]*HK(LM|CU):", _I),
     "изменяет реестр Windows"),
    (re.compile(r"\bSet-ExecutionPolicy\b", _I), "меняет политику выполнения сценариев PowerShell"),
    (re.compile(r"\b(sudo|runas|doas)\b", _I), "запускает с правами администратора"),
    (re.compile(r"\b(chmod|chown)\b[^|;&\n]*\s-R\b", _I), "рекурсивно меняет права доступа"),
    (re.compile(r"\b(takeown|icacls)\b", _I), "меняет владельца или права доступа"),
    (re.compile(r"\b(taskkill\b[^\n]*/IM|killall|pkill|Stop-Process\b[^\n]*-Name)\b", _I),
     "завершает процессы по имени (могут закрыться чужие программы)"),
    (re.compile(r"(\.ssh[\\/]|id_rsa|id_ed25519|\.aws[\\/]credentials|\.netrc\b|\.git-credentials|\.pypirc)", _I),
     "обращается к ключам или учётным данным"),
    (re.compile(r"\b(printenv|env\s*$|Get-ChildItem\s+env:|gci\s+env:|\bset\s*$)", _I | re.M),
     "выводит переменные окружения (там могут быть ключи)"),
]

_ABS_PATH = re.compile(r"""(?:(?<=[\s"'=(])|^)((?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/)[^\s"'|;&<>()]*)""")
_IGNORED_PREFIXES = ("/dev/", "/proc/self")


@dataclass
class Risk:
    reasons: list = field(default_factory=list)
    dangerous: bool = False     # опасная команда
    outside: bool = False       # обращение за пределы папки проекта

    @property
    def flagged(self):
        return self.dangerous or self.outside


def command_risks(command):
    seen, out = set(), []
    for rx, reason in DANGEROUS:
        if rx.search(command or "") and reason not in seen:
            seen.add(reason)
            out.append(reason)
    if "принудительно переписывает или удаляет ветки в удалённом репозитории" in seen:
        out = [r for r in out if r != "отправляет изменения в удалённый репозиторий"]
    return out


def _real(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(path))))


def inside(path, workspace):
    """Путь внутри папки проекта (с учётом символических ссылок)."""
    if not path or not workspace:
        return False
    p, root = _real(path), _real(workspace)
    return p == root or p.startswith(root.rstrip("\\/") + os.sep)


def outside_paths(paths, workspace):
    out = []
    for p in paths:
        if not p or p.startswith(_IGNORED_PREFIXES):
            continue
        full = p if os.path.isabs(os.path.expanduser(p)) else os.path.join(workspace, p)
        if not inside(full, workspace):
            out.append(p)
    return out


_QUOTED_PATH = re.compile(r"""(["'])((?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/)[^"'\n]*)\1""")


def command_paths(command):
    """Абсолютные пути, упомянутые в команде (эвристика): в кавычках (в том числе с пробелами) и без."""
    command = command or ""
    quoted = [m.group(2) for m in _QUOTED_PATH.finditer(command) if len(m.group(2)) > 1]
    bare = [m.group(1).rstrip(".,") for m in _ABS_PATH.finditer(_QUOTED_PATH.sub(" ", command))
            if len(m.group(1)) > 1]
    return quoted + bare


def protected_hits(paths, workspace, protected):
    """Пути внутри защищённых каталогов (файлы работающей DKP OS), если папка проекта — не в них."""
    hits = []
    for root in protected or ():
        if not root or inside(workspace, root):
            continue   # пользователь сам открыл папку работающей программы — правка ожидаема
        for p in paths:
            if not p or p.startswith(_IGNORED_PREFIXES):
                continue
            full = p if os.path.isabs(os.path.expanduser(p)) else os.path.join(workspace, p)
            if inside(full, root):
                hits.append(p)
    return hits


WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit", "Patch", "Delete")


def task_violation(tool_name, tool_input, task_root, protected=(), guarded=()):
    """Строгий режим задачи разработки (2J, S-23 §4): причина отказа или пустая строка.

    Правка файла вне копии задачи (с учётом символических ссылок и точек соединения — путь сравнивается
    после ``realpath``) и в файлах работающей DKP OS отклоняется **без вопроса пользователю**. Команда
    оболочки отклоняется, если упоминает существующие пути в охраняемых каталогах ``guarded`` (основная
    рабочая копия, работающая DKP OS, домашний каталог пользователя) вне копии задачи или выполняется не
    в копии задачи; системные программы (``powershell.exe``, ``/usr/bin``) не мешают. Это техническая
    граница уровня подтверждений DKP OS, а не песочница: она действует для запросов, которые агент
    передаёт DKP OS."""
    inp = tool_input if isinstance(tool_input, dict) else {}
    paths = [inp.get(k) for k in ("file_path", "notebook_path", "path") if inp.get(k)]
    paths += [c.get("path") for c in inp.get("changes") or [] if isinstance(c, dict) and c.get("path")]
    if tool_name in WRITE_TOOLS or paths:
        far = outside_paths(paths, task_root)
        if far:
            return "правка вне копии задачи разработки: " + ", ".join(far[:3])
        hits = protected_hits(paths, task_root, protected)
        if hits:
            return "правка файлов работающей DKP OS: " + ", ".join(hits[:3])
    if tool_name in ("Bash", "PowerShell"):
        cmd = str(inp.get("command", ""))
        found = [p for p in command_paths(cmd) if os.path.exists(os.path.expanduser(p))]
        far = [p for p in outside_paths(found, task_root)
               if any(inside(p if os.path.isabs(os.path.expanduser(p)) else os.path.join(task_root, p), g)
                      for g in tuple(guarded) + tuple(protected) if g)]
        cwd = inp.get("cwd")
        if cwd and not inside(cwd, task_root):
            far.append(cwd)
        if far:
            return "команда обращается к путям вне копии задачи разработки: " + ", ".join(far[:3])
    return ""


def assess(tool_name, tool_input, workspace, protected=()):
    """Риск запроса агента: ``tool_name`` и ``tool_input`` — как в запросе разрешения. ``protected`` —
    каталоги, которые агент не должен менять в обычной работе (файлы работающей DKP OS, 2J)."""
    inp = tool_input if isinstance(tool_input, dict) else {}
    risk = Risk()
    if protected:
        cand = [inp.get(k) for k in ("file_path", "notebook_path", "path", "cwd") if inp.get(k)]
        cand += [c.get("path") for c in inp.get("changes") or [] if isinstance(c, dict)]
        cand += command_paths(str(inp.get("command", "")))
        hits = protected_hits(cand, workspace, protected)
        if hits:
            risk.dangerous = True
            risk.reasons.append("затрагивает файлы работающей DKP OS: " + ", ".join(hits[:3]))
    if tool_name in ("Bash", "PowerShell"):
        cmd = str(inp.get("command", ""))
        reasons = command_risks(cmd)
        if reasons:
            risk.dangerous = True
            risk.reasons += reasons
        far = outside_paths([p for p in command_paths(cmd) if os.path.exists(os.path.expanduser(p))], workspace)
        cwd = inp.get("cwd")
        if cwd and not inside(cwd, workspace):
            far.append(cwd)
        if far:
            risk.outside = True
            risk.reasons.append("обращается к путям вне папки проекта: " + ", ".join(far[:3]))
        return risk
    paths = [inp.get(k) for k in ("file_path", "notebook_path", "path") if inp.get(k)]
    paths += [c.get("path") for c in inp.get("changes") or [] if isinstance(c, dict)]
    far = outside_paths(paths, workspace)
    if far:
        risk.outside = True
        risk.reasons.append("файл вне папки проекта: " + ", ".join(far[:3]))
    return risk
