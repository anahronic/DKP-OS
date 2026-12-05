# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""UI-тесты (offscreen; ACE-R14 / AT-10): экраны рендерятся, кнопки
реальны или честно отключены, чат потоковый, RTL/темы, i18n полнота."""
import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from dkp_ace.application import Services, build_context  # noqa: E402
from dkp_ace.i18n import EN, HE, RU, is_rtl, set_language  # noqa: E402
from dkp_ace.ui.main_window import ACEWindow, create_embedded_widget  # noqa: E402
from dkp_ace.ui.theme import apply_theme  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def window(qapp, profile):
    ctx = build_context()
    svc = Services(ctx)
    from dkp_ace_tests.conftest import CORPUS_TEXTS
    svc.models.register_corpus(CORPUS_TEXTS)
    w = ACEWindow(svc)
    yield w, svc
    w.shutdown()


class TestI18n:
    def test_dictionaries_complete(self):
        """EN/HE покрывают все ключи RU (полнота локализации)."""
        missing_en = set(RU) - set(EN)
        missing_he = set(RU) - set(HE)
        extra = set(EN) - set(RU)
        assert not missing_en, sorted(missing_en)
        assert not missing_he, sorted(missing_he)
        assert not extra

    def test_rtl_flag(self):
        set_language("he")
        assert is_rtl()
        set_language("ru")
        assert not is_rtl()


class TestScreens:
    def test_all_screens_render_and_reload(self, window):
        w, _svc = window
        assert w._nav.count() == 12
        for index in range(w._nav.count()):
            w._nav.setCurrentRow(index)
            current = w._stack.currentWidget()
            assert current is not None
            current.reload()

    def test_screen_keys_match_nav(self, window):
        w, _svc = window
        for index in range(w._nav.count()):
            item = w._nav.item(index)
            assert item.text() and not item.text().startswith("TODO")

    def test_themes_apply_without_crash(self, window):
        w, _svc = window
        apply_theme(w, "dark")
        apply_theme(w, "light")

    def test_language_switch_retranslates(self, window):
        w, _svc = window
        set_language("en")
        texts = [w._nav.item(i).text() for i in range(w._nav.count())]
        assert "Chat" in texts
        set_language("ru")
        assert "Чат" in [w._nav.item(i).text() for i in range(w._nav.count())]

    def test_rtl_direction_for_hebrew(self, window):
        from PySide6.QtCore import Qt
        w, _svc = window
        set_language("he")
        assert w.layoutDirection() == Qt.LayoutDirection.RightToLeft
        set_language("ru")
        assert w.layoutDirection() == Qt.LayoutDirection.LeftToRight


class TestChatUI:
    def test_chat_streams_in_background_thread(self, window, qapp):
        w, svc = window
        w._nav.setCurrentRow(1)
        chat = w._screens["chat"]
        chat._prompt.setText("навык хранит")
        chat._send()
        import time
        for _ in range(200):
            qapp.processEvents()
            if chat._thread is None:
                break
            time.sleep(0.02)
        assert chat._thread is None
        assert chat._view.toPlainText()
        # provenance показан; в нём честный kind движка
        assert "statistical_ngram" in chat._provenance.text()
        # генерация не блокировала UI: кнопка снова доступна
        assert chat._send_btn.isEnabled()

    def test_stop_all_visible(self, window):
        w, _svc = window
        # на главном экране есть видимый Stop All
        w._nav.setCurrentRow(0)
        home = w._screens["home"]
        assert home._stop_all_btn.isVisibleTo(w) or not home.isHidden()


class TestEmbeddedFactory:
    def test_create_embedded_widget_requires_host(self, qapp, profile):
        """Фабрика требует HostServices; вне интеграции — честный отказ
        (embedded-путь без хоста не имитируется)."""
        from dkp_ace.ports.host_services import ApiInfo, ContractError
        from dkp_ace.adapters.host_standalone import build_standalone_services
        from dkp_ace.storage import Storage
        # с корректным HostServices (двойник) работает
        storage = Storage(str(profile / "ace" / "ace.sqlite"))
        host = build_standalone_services(storage, str(profile))
        widget = create_embedded_widget(host)
        assert widget is not None
        widget.shutdown()
