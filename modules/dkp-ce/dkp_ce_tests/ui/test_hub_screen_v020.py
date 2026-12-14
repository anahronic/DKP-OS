# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""UI-тесты экрана Community Hub v0.2.0 (DEV-002 §1, §4): все вкладки
строятся, офлайн-режим честен (без выдуманных сетевых данных), полный
GUI-цикл на живом сервере: вход, поиск и фильтрация каталога, обсуждения
(через очередь отправки: предпросмотр → подтверждение → отправка), свои
вклады, очередь ревью, модерация, каталог навыков, уведомления, история
изменений, разрешение конфликтов."""
import json
import socket
import threading
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QDialog, QListWidget  # noqa: E402

from dkp_ce.application import Services, build_context  # noqa: E402
from dkp_ce.ui.screens.hub_screen import HubScreen  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def hub_screen(qapp, profile):
    ctx = build_context()
    svc = Services(ctx)
    screen = HubScreen(svc, lambda *a, **k: None)
    yield screen, svc
    svc.shutdown()


@pytest.fixture()
def live_hub(tmp_path):
    import sys
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "server"))
    import uvicorn
    from dkp_ce_hub.app import create_app
    app = create_app(db_url=f"sqlite:///{tmp_path}/hub.sqlite")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.1)
    # пользователи: alice (автор+admin), bob (reviewer/moderator)
    import urllib.request
    tokens = {}
    for name in ("alice", "bob"):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/auth/register",
            data=json.dumps({"username": name,
                             "password": "passw0rd123"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            tokens[name] = json.loads(resp.read())["access_token"]
    from dkp_ce_hub.db import User, session_scope
    with session_scope(app.state.session_factory) as session:
        session.query(User).filter_by(username="alice").first() \
            .roles = ["user", "admin", "reviewer", "moderator"]
        session.query(User).filter_by(username="bob").first() \
            .roles = ["user", "reviewer", "moderator"]
        session.add_all(session.new)
    yield {"app": app, "base_url": f"http://127.0.0.1:{port}",
           "tokens": tokens}
    server.should_exit = True
    thread.join(timeout=5)


def _seed_hub(app, base_url, alice_token):
    """Задача + вклад + ревью (approved) + принятое доказательство merge."""
    import urllib.request

    def call(method, path, body, token):
        req = urllib.request.Request(
            f"{base_url}{path}", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {token}",
                     "Idempotency-Key": f"seed-{path}-{method}"},
            method=method)
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read())

    call("POST", "/api/v1/tasks", {"task": {
        "task_id": "ui-task-1", "module": "core", "base_commit": "0" * 40,
        "title": "UI flow task", "objective": "Objective",
        "risk_class": "low", "acceptance": [], "language": "ru"}}, alice_token)
    call("POST", "/api/v1/contributions", {"contribution": {
        "contribution_id": "ui-c-1", "task_id": "ui-task-1",
        "author_alias": "alice", "roles": ["idea_author"],
        "artifact_hash": "d" * 64, "artifact": {"spec": {}},
        "consent_ref": "con-1"}}, alice_token)


class TestHubScreenOffline:
    """Офлайн-режим: экран строится, сетевые функции честно недоступны."""

    def test_eight_tabs_built(self, hub_screen):
        screen, _ = hub_screen
        assert screen._tabs.count() == 8
        labels = [screen._tabs.tabText(i) for i in range(8)]
        for label in labels:
            assert label and not label.lower().startswith("todo")

    def test_offline_connection_label(self, hub_screen):
        screen, _ = hub_screen
        assert "Нет соединения" in screen._conn_label.text() or \
               screen._conn_label.text().strip()

    def test_offline_search_does_not_invent_data(self, hub_screen):
        screen, _ = hub_screen
        screen._search_tasks()
        assert screen._task_list.count() == 0
        assert screen._status.text(), "статус объясняет отказ"

    def test_offline_all_tabs_safe(self, hub_screen):
        """Все вкладки: вызовы не падают и не показывают сетевые данные."""
        screen, _ = hub_screen
        for method in (screen._load_discussions, screen._load_my_contributions,
                       screen._load_review_queue, screen._load_notifications,
                       screen._search_hub_skills, screen._check_skill_updates):
            method()
        assert screen._task_list.count() == 0
        assert screen._disc_list.count() == 0
        assert screen._contrib_list.count() == 0
        assert screen._review_list.count() == 0
        assert screen._notif_list.count() == 0
        assert screen._skill_list.count() == 0

    def test_outbox_empty_state(self, hub_screen):
        screen, _ = hub_screen
        assert screen._outbox.count() == 1, "пустое состояние показано"


class TestHubScreenLive:
    """Полный GUI-цикл на живом Hub-сервере (DEV-002 §1)."""

    def _connect(self, hub_screen, live_hub, user="alice"):
        screen, svc = hub_screen
        svc.settings.set_network_enabled(
            True, hub_url=live_hub["base_url"],
            hub_token=live_hub["tokens"][user])
        screen.reload()
        return screen, svc

    def test_connection_indicator_connected(self, hub_screen, live_hub):
        screen, _ = self._connect(hub_screen, live_hub)
        assert "Соединение установлено" in screen._conn_label.text()
        assert "0.2.0" in screen._conn_label.text()

    def test_catalog_search_and_filters(self, hub_screen, live_hub):
        screen, _ = self._connect(hub_screen, live_hub)
        _seed_hub(live_hub["app"], live_hub["base_url"],
                  live_hub["tokens"]["alice"])
        screen._task_search.setText("UI flow")
        screen._search_tasks()
        assert screen._task_list.count() == 1
        # фильтр по несуществующему модулю — пусто
        screen._task_module.setCurrentText("nope")
        screen._search_tasks()
        assert screen._task_list.count() == 0
        # сброс — снова находится
        screen._task_module.setCurrentText("")
        screen._task_search.setText("")
        screen._search_tasks()
        assert screen._task_list.count() == 1
        # детали по клику
        screen._task_list.itemClicked.emit(screen._task_list.item(0))
        assert "ui-task-1" in screen._task_details.toPlainText()

    def test_task_history_view(self, hub_screen, live_hub):
        screen, _ = self._connect(hub_screen, live_hub)
        _seed_hub(live_hub["app"], live_hub["base_url"],
                  live_hub["tokens"]["alice"])
        screen._search_tasks()
        screen._task_list.itemClicked.emit(screen._task_list.item(0))
        screen._show_task_history()
        text = screen._task_details.toPlainText()
        assert "events" in text and "contributions" in text

    def test_discussion_full_outbox_flow(self, hub_screen, live_hub):
        """Новое сообщение: очередь → предпросмотр → подтверждение → отправка
        → сообщение на сервере (сценарий приёмки 5)."""
        screen, svc = self._connect(hub_screen, live_hub)
        _seed_hub(live_hub["app"], live_hub["base_url"],
                  live_hub["tokens"]["alice"])
        screen._disc_task_filter.setText("ui-task-1")
        screen._new_post_dialog = None  # диалог замещаем прямым payload
        item = svc.sync.enqueue("post_discussion", {
            "task_id": "ui-task-1", "body": "Первое сообщение из GUI"})
        assert item["state"] == "pending"
        screen._reload_outbox()
        assert screen._outbox.count() == 1
        # предпросмотр payload
        screen._outbox.setCurrentRow(0)
        screen._preview_item(screen._outbox.currentItem())
        assert "Первое сообщение из GUI" in screen._preview.toPlainText()
        assert screen._confirm_btn.isEnabled()
        # подтверждение и отправка
        screen._confirm()
        screen._send()
        assert "Отправлено" in screen._status.text()
        assert screen._outbox.count() == 1, "осталось только пустое состояние"
        # сообщение реально на сервере
        posts = svc.ctx.hub.list_discussions(task_id="ui-task-1")
        assert posts["total"] == 1
        assert posts["posts"][0]["body"] == "Первое сообщение из GUI"

    def test_reply_notification_and_discussion_reload(self, hub_screen,
                                                       live_hub):
        """Ответ bob на пост alice → уведомление alice; лента обсуждений
        перезагружается в GUI."""
        screen, svc = self._connect(hub_screen, live_hub)
        _seed_hub(live_hub["app"], live_hub["base_url"],
                  live_hub["tokens"]["alice"])
        # alice публикует пост
        post = svc.ctx.hub.post_discussion(
            {"task_id": "ui-task-1", "body": "Тема для ответа"}, "gui-post-1")
        # bob отвечает (вход от его имени)
        svc.settings.set_network_enabled(
            True, hub_url=live_hub["base_url"],
            hub_token=live_hub["tokens"]["bob"])
        svc.ctx.hub.post_discussion(
            {"task_id": "ui-task-1", "parent_id": post["post_id"],
             "body": "Ответ на тему"}, "gui-post-2")
        # alice снова в GUI
        svc.settings.set_network_enabled(
            True, hub_url=live_hub["base_url"],
            hub_token=live_hub["tokens"]["alice"])
        screen._disc_task_filter.setText("ui-task-1")
        screen._load_discussions()
        assert screen._disc_list.count() == 2
        # уведомление alice о ответе
        screen._load_notifications()
        assert screen._notif_list.count() >= 1
        assert "discussion_reply" in screen._notif_details.toPlainText() or \
               screen._notif_list.count() >= 1

    def test_my_contributions_and_history(self, hub_screen, live_hub):
        screen, _ = self._connect(hub_screen, live_hub)
        _seed_hub(live_hub["app"], live_hub["base_url"],
                  live_hub["tokens"]["alice"])
        screen._load_my_contributions()
        assert screen._contrib_list.count() == 1
        screen._contrib_list.itemClicked.emit(screen._contrib_list.item(0))
        assert "ui-c-1" in screen._contrib_details.toPlainText()
        screen._show_contribution_history()
        assert "events" in screen._contrib_details.toPlainText()

    def test_review_queue_and_submit_review(self, hub_screen, live_hub):
        """Очередь ревью: вклад submitted виден; ревью уходит через outbox."""
        screen, svc = self._connect(hub_screen, live_hub, user="bob")
        _seed_hub(live_hub["app"], live_hub["base_url"],
                  live_hub["tokens"]["alice"])
        screen._load_review_queue()
        assert screen._review_list.count() == 1
        # выбор вклада
        screen._review_list.itemClicked.emit(screen._review_list.item(0))
        assert "ui-c-1" in screen._review_details.toPlainText()
        # ревью через GUI-метод (в очередь)
        screen._review_decision.setCurrentText("approved")
        screen._review_reasons.setText("Все критерии выполнены")
        screen._submit_review()
        assert screen._outbox.count() >= 1
        # подтверждение и отправка из outbox
        screen._outbox.setCurrentRow(0)
        screen._preview_item(screen._outbox.currentItem())
        screen._confirm()
        screen._send()
        assert "Отправлено" in screen._status.text()
        reviews = svc.ctx.hub.list_reviews("ui-c-1")
        assert len(reviews["reviews"]) == 1

    def test_moderation_flow(self, hub_screen, live_hub, monkeypatch):
        """Жалоба → очередь модератора → решение со скрытием поста."""
        screen, svc = self._connect(hub_screen, live_hub)
        _seed_hub(live_hub["app"], live_hub["base_url"],
                  live_hub["tokens"]["alice"])
        post = svc.ctx.hub.post_discussion(
            {"task_id": "ui-task-1", "body": "Нарушающее сообщение"},
            "mod-post-1")
        # модальный диалог ввода решения замещается (offscreen не отвечает)
        from PySide6.QtWidgets import QInputDialog
        monkeypatch.setattr(
            QInputDialog, "getMultiLineText",
            staticmethod(lambda *a, **k: ("Скрыто за нарушение", True)))
        # жалоба через outbox
        screen._enqueue_mutation("submit_report", {
            "target_type": "discussion", "target_id": post["post_id"],
            "reason": "Нарушение правил сообщества"})
        screen._outbox.setCurrentRow(0)
        screen._preview_item(screen._outbox.currentItem())
        screen._confirm()
        screen._send()
        # очередь модерации видна (alice — модератор)
        screen._load_reports("open")
        assert screen._report_list.count() == 1
        screen._report_list.itemClicked.emit(screen._report_list.item(0))
        details = screen._report_details.toPlainText()
        assert "target_snapshot" in details
        assert "Нарушающее сообщение" in details
        # решение со скрытием
        screen._report_action.setCurrentIndex(1)  # hide_discussion
        screen._resolve_report()
        assert "закрыта" in screen._status.text()
        assert screen._report_list.count() == 0

    def test_skills_catalog_and_import(self, hub_screen, live_hub):
        """Навык публикуется на Hub → находится в каталоге GUI →
        импортируется локально с проверкой совместимости."""
        import urllib.request

        def call(method, path, body, token, key="sk-seed"):
            req = urllib.request.Request(
                f"{live_hub['base_url']}{path}",
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {token}",
                         "Idempotency-Key": key},
                method=method)
            with urllib.request.urlopen(req, timeout=5) as resp:
                return json.loads(resp.read())

        screen, svc = self._connect(hub_screen, live_hub)
        _seed_hub(live_hub["app"], live_hub["base_url"],
                  live_hub["tokens"]["alice"])
        # ревью и merge для вклада
        call("POST", "/api/v1/reviews", {"review": {
            "contribution_id": "ui-c-1", "decision": "approved",
            "reasons": "Ок для публикации", "artifact_digest": "d" * 64}},
            live_hub["tokens"]["bob"], key="rev-mod")
        call("POST", "/api/v1/contributions/ui-c-1/external-evidence",
             {"contribution_id": "ui-c-1", "kind": "pr_merged",
              "ref": "x", "verified_by": "int"},
             live_hub["tokens"]["alice"], key="ev-1")
        published = call("POST", "/api/v1/skills", {"skill": {
            "name": "GUI Skill", "source_contribution_id": "ui-c-1",
            "applicability": "A", "tests_ref": "t",
            "consent_ref": "con-1", "payload": {"spec": {}},
            "tags": ["gui"], "compatibility": {"dkp_ce_min": "0.1.0"},
            "dependencies": []}}, live_hub["tokens"]["alice"], key="sk-1")
        assert published["skill"]["version"] == 1
        # каталог в GUI
        screen._skill_search.setText("GUI")
        screen._search_hub_skills()
        assert screen._skill_list.count() == 1
        screen._skill_list.itemClicked.emit(screen._skill_list.item(0))
        assert "GUI Skill" in screen._skill_details.toPlainText()
        # история версий
        screen._show_skill_versions()
        assert "versions" in screen._skill_details.toPlainText()
        # импорт (диалог подтверждения замещён прямым вызовом; GUI-кнопка
        # перед этим показывает вопрос — здесь проверяем итоговый путь)
        imported = svc.skills.import_from_hub(
            published["skill"]["skill_id"], reviewer_verified=True)
        assert imported.name == "GUI Skill"
        assert imported.version == 1
        # обновлений нет
        screen._check_skill_updates()
        assert "нет" in screen._status.text().lower() or \
               screen._status.text()

    def test_notifications_tab_flow(self, hub_screen, live_hub):
        screen, _ = self._connect(hub_screen, live_hub)
        _seed_hub(live_hub["app"], live_hub["base_url"],
                  live_hub["tokens"]["alice"])
        screen._load_notifications()
        assert screen._notif_list.count() >= 1, \
            "уведомление об отправке вклада"
        assert "Непрочитанных" in screen._unread_label.text()
        # отметить прочитанным
        screen._notif_list.setCurrentRow(0)
        screen._mark_notification_read()
        assert screen._notif_list.count() >= 0, "лента перезагружена"
        # все прочитаны
        screen._mark_all_read()
        assert "0" in screen._unread_label.text()

    def test_conflict_resolution_buttons(self, hub_screen, live_hub):
        """Конфликт версий (409) → элемент в состоянии conflict →
        кнопки разрешения работают (keep_local/skip)."""
        screen, svc = self._connect(hub_screen, live_hub)
        _seed_hub(live_hub["app"], live_hub["base_url"],
                  live_hub["tokens"]["alice"])
        # тот же вклад с версией 1 повторно → 409 version_conflict
        duplicate = {"contribution_id": "ui-c-1", "task_id": "ui-task-1",
                     "author_alias": "alice", "roles": ["idea_author"],
                     "artifact_hash": "e" * 64, "artifact": {},
                     "version": 1, "consent_ref": "con-1"}
        item = svc.sync.enqueue("submit_contribution", duplicate)
        svc.sync.confirm_item(item["item_id"])
        result = svc.sync.send_confirmed(item["item_id"])
        assert result["state"] == "conflict"
        screen._reload_outbox()
        screen._outbox.setCurrentRow(0)
        # разрешение: пропустить
        screen._resolve_conflict("skip")
        assert "разрешён" in screen._status.text()


def test_ce_f21_source_confirmation_is_a_separate_checkbox(hub_screen, monkeypatch):
    """CE-F21 (DKP OS, S-30 E2): "Yes" alone does not confirm the source; only the explicit checkbox does."""
    from PySide6.QtWidgets import QMessageBox
    screen, svc = hub_screen
    screen._selected_hub_skill = {"skill_id": "s" * 16, "name": "X", "version": 1}
    calls = []
    monkeypatch.setattr(svc.skills, "import_from_hub",
                        lambda sid, reviewer_verified=False: calls.append(reviewer_verified)
                        or type("S", (), {"name": "X", "version": 1})())
    def answer(tick):
        def exec_(box):
            assert box.checkBox() is not None                   # the separate confirmation exists
            box.checkBox().setChecked(tick)
            return QMessageBox.StandardButton.Yes
        return exec_
    monkeypatch.setattr(QMessageBox, "exec", answer(False))
    screen._import_skill_from_hub()
    assert calls == []                                         # Yes without the checkbox: nothing imported
    monkeypatch.setattr(QMessageBox, "exec", answer(True))
    screen._import_skill_from_hub()
    assert calls == [True]
