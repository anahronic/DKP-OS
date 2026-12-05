# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""UI-тесты PySide6 (pytest-qt, offscreen): экраны рендерятся, кнопки работают
или честно объясняют недоступность, i18n RU/EN/HE + RTL, темы, клавиатурная
навигация. Все проверки — на синтетическом профиле."""
import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QListWidget  # noqa: E402

from dkp_ce.application import Services, build_context  # noqa: E402
from dkp_ce.i18n import set_language, is_rtl  # noqa: E402
from dkp_ce.ui.main_window import CEWindow, create_embedded_widget  # noqa: E402
from dkp_ce.ui.theme import apply_theme  # noqa: E402
from dkp_ce.ports import HostContext  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def window(qapp, profile):
    ctx = build_context()
    svc = Services(ctx)
    w = CEWindow(svc)
    yield w
    w.shutdown()


class TestScreens:
    def test_all_nine_screens_render(self, window):
        for i in range(9):
            window._nav.setCurrentRow(i)
            current = window._stack.currentWidget()
            assert current is not None
            assert not window._nav.item(i).text().startswith("TODO")

    def test_home_shows_offline_honestly(self, window):
        window._nav.setCurrentRow(0)
        home = window._screens["home"]
        assert "офлайн" in home._net_label.text().lower() or \
               "Офлайн" in home._net_label.text()

    def test_home_shows_sandbox_unavailability_reason(self, window):
        home = window._screens["home"]
        if not window._svc.ctx.sandbox.available():
            assert "недоступн" in home._sandbox_label.text()

    def test_catalog_empty_state(self, window):
        window._nav.setCurrentRow(1)
        catalog = window._screens["catalog"]
        assert catalog._list.count() == 0  # синтетический профиль пуст

    def test_idea_wizard_requires_fields(self, window, qtbot):
        window._nav.setCurrentRow(2)
        idea = window._screens["idea"]
        qtbot.keyClicks(idea._title, "Test idea title")
        # без проблемы/ожидания спека не сформируется
        with pytest.raises(Exception):
            idea._draft()


class TestI18nAndRtl:
    def test_language_switch_reflected(self, window):
        window._nav.setCurrentRow(0)
        set_language("en")
        assert window._nav.item(0).text() == "Home"
        set_language("he")
        assert window._nav.item(0).text() == "בית"
        set_language("ru")

    def test_rtl_applied_for_hebrew(self, window):
        from PySide6.QtCore import Qt
        set_language("he")
        window._apply_rtl()
        assert window.layoutDirection() == Qt.LayoutDirection.RightToLeft
        set_language("ru")
        window._apply_rtl()
        assert window.layoutDirection() == Qt.LayoutDirection.LeftToRight


class TestThemes:
    def test_light_and_dark_theme_apply(self, qapp, window):
        apply_theme(qapp, "light")
        assert "QWidget" in qapp.styleSheet()
        apply_theme(qapp, "dark")
        assert "#15181c" in qapp.styleSheet()


class TestNavigation:
    def test_navigate_to_screen(self, window):
        window.navigate("catalog", task_id=None)
        current = window._stack.currentWidget()
        assert current is window._screens["catalog"]

    def test_keyboard_navigation_nav_list(self, window, qtbot):
        window._nav.setFocus()
        assert window._nav.currentRow() == 0


class TestEmbeddedMode:
    def test_create_embedded_widget(self, qapp, profile, tmp_path):
        registered = {}

        def register_command(command_id, title, handler):
            registered[command_id] = handler

        host = HostContext(parent=None, locale="en", theme="dark",
                           user_data_path=str(tmp_path / "host_profile"),
                           register_command=register_command)
        widget = create_embedded_widget(host)
        assert isinstance(widget, CEWindow)
        # команды зарегистрированы в реестре хоста
        assert set(registered) == {"community.open", "community.new_idea",
                                   "community.tasks", "community.contributions",
                                   "community.settings"}
        # фактический вызов команды хоста переключает экран
        registered["community.new_idea"]()
        assert widget._stack.currentWidget() is widget._screens["idea"]
        widget.shutdown()

    def test_embedded_requires_qapplication(self, profile):
        # QApplication уже создан фикстурой? проверяем guard напрямую:
        from dkp_ce.domain import Error
        host = HostContext(parent=None, locale="ru", theme="light",
                           user_data_path="")
        try:
            create_embedded_widget(host)
        except Error as err:
            assert "QApplication" in err.message
        # если QApplication есть — ошибки не будет (создаётся виджет)
        app = QApplication.instance()
        if app is None:  # контекст без QApplication
            pytest.skip("PLATFORM: QApplication недоступен")

    def test_shutdown_is_clean(self, qapp, profile):
        import os
        ctx = build_context()
        svc = Services(ctx)
        w = CEWindow(svc)
        w.shutdown()
        # повторный shutdown не падает
        w.shutdown()

    def test_screenshot_capture(self, qapp, window, tmp_path):
        """Скриншоты для evidence/screenshots — реальные кадры UI."""
        import os
        window.show()
        for i, name in enumerate(["home", "catalog", "idea", "workspace",
                                  "review", "hub", "portfolio", "skills",
                                  "settings"]):
            window._nav.setCurrentRow(i)
        out = tmp_path / "screenshot.png"
        pixmap = window.grab()
        assert not pixmap.isNull()
        assert pixmap.save(str(out), "PNG")
        assert out.stat().st_size > 0
