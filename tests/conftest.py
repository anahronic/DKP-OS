# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Общая инфраструктура тестов DKPReadEditor / DKP OS (контур Testing).

* Изолированный профиль: DKP_PROFILE_DIR указывает на временную папку ДО импорта пакета,
  поэтому тесты не трогают реестр Windows и %APPDATA% пользователя (см. dkpreadeditor/profile.py).
* Qt без окна: QT_QPA_PLATFORM=offscreen (можно переопределить переменной окружения).
* Модальные окна QMessageBox подменяются записывающими заглушками; неожиданный QInputDialog,
  а также любое QMessageBox.critical (если тест не помечен allow_errors) — провал теста.
"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Права каталога профиля — как у настоящего профиля (наследуются от каталога пользователя), а не «только
# владелец», которые tempfile.mkdtemp ставит в Python 3.12.4+ на Windows: иначе файлы, созданные песочницей
# Codex от имени её учётной записи, недоступны пользователю (испытание tests/real, S-23 §5)
_PROFILE = os.path.join(tempfile.gettempdir(), f"dkp-test-profile-{os.urandom(6).hex()}")
os.makedirs(_PROFILE)
os.environ["DKP_PROFILE_DIR"] = _PROFILE
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if (sys.platform == "win32" and os.environ["QT_QPA_PLATFORM"] == "offscreen"
        and "QT_QPA_FONTDIR" not in os.environ):
    # offscreen-платформа Qt не видит системные шрифты Windows без явного каталога
    os.environ["QT_QPA_FONTDIR"] = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
atexit.register(shutil.rmtree, _PROFILE, True)

import pytest  # noqa: E402
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox  # noqa: E402


# реальные испытания с настоящими агентами (tests/real) — только по явному запросу: нужны учётные записи,
# сеть и лимиты поставщиков; в обычном прогоне они не собираются (а не пропускаются)
collect_ignore = [] if os.environ.get("DKP_REAL_AGENTS") == "1" else ["real"]


def pytest_configure(config):
    config.addinivalue_line("markers", "allow_errors: тест ожидает окно ошибки (QMessageBox.critical)")


class DialogRecorder:
    """Записывает вызовы модальных окон; ответы можно настроить в тесте."""

    def __init__(self):
        self.calls = []
        self.answer = QMessageBox.Yes      # ответ на question / warning(Yes|No)
        self.save_path = None              # ответ QFileDialog.getSaveFileName
        self.inputs = {}                   # подстрока заголовка QInputDialog -> (значение, ok)

    def errors(self):
        return [c for c in self.calls if c[0] == "critical"]

    def kinds(self, kind):
        return [c[1] for c in self.calls if c[0] == kind]


@pytest.fixture(autouse=True)
def dialogs(monkeypatch, request):
    rec = DialogRecorder()

    def box(kind, ret):
        def f(*a, **k):
            text = a[2] if len(a) > 2 else k.get("text", "")
            rec.calls.append((kind, str(text)))
            return ret()
        return f

    monkeypatch.setattr(QMessageBox, "question", box("question", lambda: rec.answer))
    monkeypatch.setattr(QMessageBox, "warning", box("warning", lambda: rec.answer))
    monkeypatch.setattr(QMessageBox, "information", box("information", lambda: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "critical", box("critical", lambda: QMessageBox.Ok))

    def get_save(*a, **k):
        rec.calls.append(("save_dialog", str(a[1:3])))
        if rec.save_path is None:
            raise AssertionError(f"Unexpected QFileDialog.getSaveFileName: {a[1:3]}")
        return rec.save_path, ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", get_save)

    def make_input(name):
        def f(*a, **k):
            title = str(a[1]) if len(a) > 1 else ""
            rec.calls.append(("input", title))
            for key, value in rec.inputs.items():
                if key in title:
                    return value
            raise AssertionError(f"Unexpected QInputDialog.{name}: {title!r}")
        return f

    for name in ("getText", "getInt", "getItem", "getMultiLineText", "getDouble"):
        monkeypatch.setattr(QInputDialog, name, make_input(name))

    yield rec
    errs = rec.errors()
    if errs and request.node.get_closest_marker("allow_errors") is None:
        pytest.fail(f"Показано окно ошибки: {errs}")


@pytest.fixture(scope="session")
def app(qapp):
    """QApplication, настроенный как в main.py (имя, стиль, тема, шрифт)."""
    from dkpreadeditor import theme
    from dkpreadeditor.utils import APP_NAME

    qapp.setApplicationName(APP_NAME)
    qapp.setStyle("Fusion")
    theme.apply_theme(qapp)
    theme.apply_font(qapp)
    yield qapp
    # KL-035: фоновые задачи и диспетчеры — до разрушения Qt в конце сеанса тестов
    from dkpreadeditor.shell.host import shutdown_core_services
    shutdown_core_services(timeout=10)


@pytest.fixture
def main_window(app, qtbot, dialogs):
    from dkpreadeditor.core.commands import REGISTRY
    from dkpreadeditor.mainwindow import MainWindow
    from dkpreadeditor.utils import settings

    # языковые серверы (отдельные процессы) — только в тестах, которые включают их явно
    settings().setValue("lsp/enabled", False)
    settings().remove("debug/breakpoints")  # точки останова прошлых тестов
    w = MainWindow()
    qtbot.addWidget(w)
    start = len(REGISTRY.journal)
    yield w
    dialogs.answer = QMessageBox.Discard  # закрыть вкладки без сохранения
    for i in reversed(range(w.tabs.count())):
        w.close_tab(i)
    w.autosaver.shutdown()  # черновики сеанса окна не должны выглядеть аварийными для следующих тестов
    w.agents.shutdown()  # процессы агента, запущенные тестом
    w.terminal.shutdown()  # процессы терминалов, открытых тестом
    w.code.shutdown()  # языковые серверы, запущенные тестом
    w.debug.shutdown()  # отлаживаемые программы
    w.diskwatch.stop()
    # подсистемы снимают команды, подписки и задачи, как в closeEvent: реестр команд общий для процесса, и
    # команды подсистем закрытого окна не должны оставаться у следующих тестов (S-30 G)
    try:
        w.modules.deactivate_all()
    except Exception:
        pass
    # фоновые задачи теста (с их процессами) завершаются до закрытия окна: следующий тест начинает с чистого
    # планировщика, а поздние доставки не приходят в удалённое окно (KL-035)
    from dkpreadeditor.core.tasks import TASKS
    for tid in TASKS.cancel_where(lambda st: True):
        TASKS.wait(tid, 10)
    qtbot.wait(10)   # доставить уже поставленные в очередь результаты, пока окно живо
    # исключения в обработчиках команд не теряются: реестр оборачивает их в CommandError("failed")
    failed = [e for e in list(REGISTRY.journal)[start:] if e.code in ("failed", "invalid_result")]
    if failed:
        pytest.fail(f"Команды завершились ошибкой: {[(e.command_id, e.code) for e in failed]}")


@pytest.fixture
def profile_dir():
    # resolve(): на CI временная папка может прийти в виде короткого имени 8.3 (RUNNER~1)
    return Path(os.environ["DKP_PROFILE_DIR"]).resolve()
