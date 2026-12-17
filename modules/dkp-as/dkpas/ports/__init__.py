# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ports — abstract port interfaces for device/host/ACE.

Standalone adapters implement these locally (see ``adapters/`` and
``host/services.py``). A native embedded build would supply host-backed
implementations.
"""
from typing import Any, Callable, Dict, Optional


class DevicePort:
    """Audio/MIDI device port interface (AS-IO)."""
    def open(self) -> None: raise NotImplementedError
    def close(self) -> None: raise NotImplementedError
    def read_input(self, n: int): raise NotImplementedError
    def write_output(self, buf) -> None: raise NotImplementedError


class HostPort:
    """Host services port interface (§3.2)."""
    def negotiate_api(self, requested: str) -> str: raise NotImplementedError


__all__ = ["DevicePort", "HostPort"]
