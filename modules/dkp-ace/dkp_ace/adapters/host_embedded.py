# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""EmbeddedHostAdapter: подключение DKP-ACE к хосту (ACE-R02; контракты 14/15).

Правила:
* права, ресурсы, хранилище, события, секреты, аудит, сеть, workspace,
  scheduler принадлежат ХОСТУ: ACE использует их через порты и никогда
  не создаёт вторую систему прав;
* отсутствующая служба (None) => зависящая функция честно отключается
  («unavailable», не обход — контракт 0.2);
* встроенный режим не повышает права: проверка идёт через Permission
  Manager хоста (default deny);
* никакой прямой импорт внутренних модулей DKP-OS, никакого глобального
  QApplication, никакой записи в чужие профили;
* снятие (deactivate) останавливает задачи, дочерние процессы и снимает
  все подписки/команды — без сирот (контракт 14).

Функции активации/деактивации (activate/deactivate) — единственная
точка входа для хоста по dkp-plugin.json (манифест контракта 14);
в standalone они не используются.
"""
from __future__ import annotations

from typing import Any, Optional

import dkp_ace.ports.host_services as hs
from dkp_ace.domain.errors import Error, ErrorCode


class EmbeddedHostAdapter:
    """Обёртка HostServices хоста с проверками контрактов.

    Не реализует ничего сам: передаёт службы хоста, проверяет версии
    (require) и фиксирует отсутствующие службы как unavailable.
    """

    def __init__(self, services: hs.HostServices):
        self._host = services
        self._registered_commands: list[str] = []
        self._unsubscribers: list[Any] = []

    @property
    def host(self) -> hs.HostServices:
        return self._host

    # -- проверка контрактов ---------------------------------------------------

    def require(self, contract: str, min_version: str) -> None:
        self._host.require(contract, min_version)

    def unavailable_reason(self, service: str) -> Optional[str]:
        """Причина недоступности службы хоста (или None, если есть)."""
        attr = getattr(self._host, service, None)
        if attr is None:
            return (f"Служба хоста {service!r} не предоставлена "
                    "(HostServices=None); функция отключена")
        return None

    # -- регистрация команд (контракт 1; пространство ace.*) ----------------------

    def register_command(self, command_id: str, title: str, handler,
                         description: str = "", params: dict | None = None,
                         category: str = "") -> None:
        command = hs.Command(id=command_id, title=title, handler=handler,
                             description=description,
                             params=params or {}, category=category)
        self._host.commands.register(command)
        self._registered_commands.append(command_id)

    def _bridge_events(self) -> None:
        """Мост внутренних событий ace.* на шину хоста (контракт 2:
        наружу — только идентификаторы и метаданные)."""

        def forward(event):
            try:
                self._host.events.publish(event.name, event.data,
                                          source="ace",
                                          correlation_id=event.correlation_id,
                                          schema=event.schema)
            except Exception:  # noqa: BLE001 — сбой моста не ломает шину
                pass

        from dkp_ace.application.context import global_event_bus
        self._unsubscribers.append(
            global_event_bus.subscribe("ace.*", forward))

    def _dispose(self) -> None:
        """Снятие: команды, подписки (контракт 14)."""
        for command_id in self._registered_commands:
            try:
                self._host.commands.unregister(command_id)
            except Exception:  # noqa: BLE001 — снятие не падает
                pass
        self._registered_commands.clear()
        for unsubscribe in self._unsubscribers:
            try:
                unsubscribe()
            except Exception:  # noqa: BLE001
                pass
        self._unsubscribers.clear()


class PluginHandle:
    """Хэндл плагина (контракт 14): deactivate останавливает всё."""

    def __init__(self, adapter: EmbeddedHostAdapter, services):
        self._adapter = adapter
        self._services = services

    def deactivate(self) -> None:
        # 1) остановить задания и дочерние процессы (LLM backend)
        try:
            self._services.stop_all("plugin_deactivate")
        except Exception:  # noqa: BLE001
            pass
        # 2) снять команды и подписки
        self._adapter._dispose()


def activate(services: hs.HostServices) -> PluginHandle:
    """Точка входа плагина (dkp-plugin.json → entry). Никаких прав
    сверх хостовых; сбой активации не должен мешать хосту."""
    adapter = EmbeddedHostAdapter(services)
    adapter.require("commands", ">=1.0,<2")
    adapter.require("storage", ">=1.0,<2")
    # отложенная сборка сервисов: application.build_services(adapter)
    from dkp_ace.application.context import build_services
    app_services = build_services(embedded=adapter)
    adapter._bridge_events()
    return PluginHandle(adapter, app_services)


def create_embedded_widget(host: hs.HostServices,
                           parent: Optional[Any] = None):
    """Фабрика встраиваемого виджета ACE (ACE-R02).

    Хост предоставляет parent; ACE НЕ создаёт QApplication и не владеет
    event loop. Возврат — QWidget главного окна ACE.
    """
    from dkp_ace.ui.main_window import ACEWindow
    adapter = EmbeddedHostAdapter(host)
    services = build_services(embedded=adapter)
    return ACEWindow(services, parent=parent)
