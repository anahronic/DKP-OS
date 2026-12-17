# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sound devices of Audio Studio inside DKP OS (DKP-DEV-011-R1, stage B).

In the module sandbox the engine never opens the sound card itself: the controller asks DKP OS HostServices
(``audio.open``) for a stream of the trusted DKP OS audio broker and opens the engine device ``shm:<ring file>``.
DKP OS checks the user's permissions (``audio.playback``, ``audio.record``), audits the access and stops the
broker when the module stops or crashes. The standalone Audio Studio window keeps opening devices directly.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional, Tuple

DEV_PLAYBACK, DEV_CAPTURE, DEV_DUPLEX = 1, 2, 3


class BrokerError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class HostDeviceBroker:
    """``request(method, params)`` is the module context's call into DKP OS (module_boot ``ctx.request``)."""

    def __init__(self, request: Callable[..., Any], state_dir: str):
        self._request = request
        self._state_dir = str(state_dir)

    def _call(self, method: str, params: Optional[dict] = None):
        try:
            return self._request(method, params or {})
        except Exception as e:                      # HostError (code, message) from module_boot
            raise BrokerError(str(getattr(e, "code", "unavailable")), str(e)) from None

    def devices(self) -> List[Dict[str, Any]]:
        res = self._call("audio.devices")
        return list(res.get("devices", [])) if isinstance(res, dict) else []

    def _default(self, output: bool) -> Optional[str]:
        devs = [d for d in self.devices() if d.get("output" if output else "input")]
        for d in devs:
            if d.get("default"):
                return d["id"]
        return devs[0]["id"] if devs else None

    def open(self, device_id: Optional[str], mode: int, sample_rate: int, channels: int, period: int) -> Tuple[str, str]:
        """Open a broker stream; returns (engine device id "shm:<ring>", stream token)."""
        play = rec = ""
        if device_id and "+" in device_id:
            play, rec = device_id.split("+", 1)
        elif device_id:
            if mode == DEV_CAPTURE:
                rec = device_id
            else:
                play = device_id
        if mode in (DEV_PLAYBACK, DEV_DUPLEX) and not play:
            play = self._default(True) or ""
        if mode in (DEV_CAPTURE, DEV_DUPLEX) and not rec:
            rec = self._default(False) or ""
        if (mode in (DEV_PLAYBACK, DEV_DUPLEX) and not play) or (mode in (DEV_CAPTURE, DEV_DUPLEX) and not rec):
            raise BrokerError("not_found", "no sound device of this direction is available through DKP OS")
        info = self._call("audio.open", {"playback": play, "record": rec, "sample_rate": int(sample_rate),
                                         "channels": int(channels), "period": int(period)})
        if not isinstance(info, dict) or "stream" not in info or "ring_rel" not in info:
            raise BrokerError("failed", "DKP OS returned an unknown audio stream description")
        rel = str(info["ring_rel"])
        if os.path.isabs(rel) or ".." in rel.replace("\\", "/").split("/"):
            raise BrokerError("failed", "DKP OS returned a ring path outside the module data")
        return "shm:" + os.path.join(self._state_dir, rel), str(info["stream"])

    def close(self, token: str) -> None:
        try:
            self._call("audio.close", {"stream": token})
        except BrokerError:
            pass                                    # the host may have stopped it already (revoked, shutdown)


__all__ = ["BrokerError", "HostDeviceBroker"]
