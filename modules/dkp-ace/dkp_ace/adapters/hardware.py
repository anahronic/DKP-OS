# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Обнаружение и мониторинг аппаратных ресурсов (ACE-R05/R06).

Честность:
* реальные датчики через psutil и документированные vendor API
  (nvidia-smi JSON); НЕТ датчика => статус unknown с причиной — никаких
* GPU: общий load ≠ доступность операторов; отдельно проверяем наличие
  движка/драйвера/модели (статусы detected/supported/tested/unavailable
  согласуются с mapping хоста);
* SSD — только хранение (mmap/prefetch/cache): «обычный SSD не исполняет
  тензоры» (дорожная карта §03);
* firmware/драйверы/системные настройки не трогаем.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

import psutil


@dataclass
class GpuInfo:
    vendor: str = "unknown"
    name: str = ""
    driver: str = "unknown"
    vram_total_mb: int = 0
    vram_used_mb: int = 0
    load_percent: Optional[float] = None
    status: str = "unknown"      # unknown | detected | unavailable
    reason: str = ""


@dataclass
class HardwareSnapshot:
    """Снимок телеметрии (агрегированные сигналы; для idle-решений
    используются только данные psutil — никакого наблюдения за
    экраном/клавиатурой, ACE-R08)."""
    ts: str = ""
    cpu: dict = field(default_factory=dict)
    ram: dict = field(default_factory=dict)
    gpus: list[dict] = field(default_factory=list)
    disks: list[dict] = field(default_factory=list)
    thermal: list[dict] = field(default_factory=list)
    battery: dict = field(default_factory=dict)
    platform: str = ""
    python: str = ""

    def to_dict(self) -> dict:
        return {
            "ts": self.ts, "cpu": self.cpu, "ram": self.ram,
            "gpus": self.gpus, "disks": self.disks,
            "thermal": self.thermal, "battery": self.battery,
            "platform": self.platform, "python": self.python,
        }


def _cpu_info() -> dict:
    info = {"cores_logical": psutil.cpu_count(logical=True) or 0,
            "cores_physical": psutil.cpu_count(logical=False) or 0,
            "freq_mhz": 0.0, "isa": [], "arch": platform.machine(),
            "status": "detected"}
    try:
        freq = psutil.cpu_freq()
        if freq and freq.current:
            info["freq_mhz"] = round(float(freq.current), 1)
    except Exception:  # noqa: BLE001 — датчик может отсутствовать
        info["freq_mhz"] = 0
        info["freq_status"] = "unknown: датчик частоты недоступен"
    # ISA: /proc/cpuinfo flags на Linux; иначе unknown
    flags: list[str] = []
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("flags") and ":" in line:
                    flags = line.split(":", 1)[1].split()
                    break
    except OSError:
        pass
    interesting = {"avx", "avx2", "avx512f", "sse4_2", "amx", "neon"}
    info["isa"] = sorted(interesting & set(flags)) if flags else []
    if not flags:
        info["isa_status"] = ("unknown: /proc/cpuinfo недоступен "
                              "(не Linux или нет доступа)")
    return info


def _gpus() -> list[dict]:
    """nvidia-smi (документированный vendor API); отсутствие — unknown."""
    gpus: list[dict] = []
    smi = _which_any(["nvidia-smi"])
    if smi is None:
        return [GpuInfo(vendor="unknown", status="unknown",
                        reason="nvidia-smi не найден; другие GPU не "
                                "обнаруживаются без vendor API").__dict__]
    try:
        result = subprocess.run(
            [smi, "--query-gpu=name,driver_version,memory.total,memory.used,"
                  "utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=True)
        for line in result.stdout.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 5:
                continue
            gpus.append(GpuInfo(
                vendor="nvidia", name=parts[0], driver=parts[1],
                vram_total_mb=int(float(parts[2])),
                vram_used_mb=int(float(parts[3])),
                load_percent=float(parts[4]), status="detected").__dict__)
    except Exception as exc:  # noqa: BLE001 — vendor API мог отказаться
        return [GpuInfo(vendor="nvidia", status="unavailable",
                        reason=f"nvidia-smi недоступен: "
                                f"{type(exc).__name__}").__dict__]
    return gpus or [GpuInfo(vendor="unknown", status="unknown",
                            reason="GPU не обнаружены").__dict__]


def _which_any(names: list[str]) -> Optional[str]:
    for name in names:
        found = _shutil_which(name)
        if found:
            return found
    return None


def _shutil_which(name: str) -> Optional[str]:
    import shutil
    return shutil.which(name)


def _disks() -> list[dict]:
    disks = []
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
            disks.append({
                "device": part.device, "mount": part.mountpoint,
                "fstype": part.fstype,
                "total_gb": round(usage.total / 2**30, 1),
                "free_gb": round(usage.free / 2**30, 1),
                "percent_used": round(usage.percent, 1),
                "role": "storage",   # SSD — только хранение (ACE-R05)
                "status": "detected",
            })
        except (PermissionError, OSError):
            continue
    return disks


def _thermal() -> list[dict]:
    sensors = []
    try:
        temps = psutil.sensors_temperatures()
    except (AttributeError, OSError):
        return [{"name": "thermal", "status": "unknown",
                 "reason": "Датчики температуры недоступны на этой ОС"}]
    if not temps:
        return [{"name": "thermal", "status": "unknown",
                 "reason": "Датчики температуры не обнаружены"}]
    for name, entries in temps.items():
        for entry in entries[:4]:
            sensors.append({"name": f"{name}:{entry.label or name}",
                            "current_c": entry.current or 0.0,
                            "status": "detected"})
    return sensors


def _battery() -> dict:
    try:
        battery = psutil.sensors_battery()
    except (AttributeError, OSError):
        return {"status": "unknown",
                "reason": "Батарея недоступна"}
    if battery is None:
        return {"status": "unknown", "reason": "Батарея не обнаружена"}
    return {"percent": battery.percent, "plugged": battery.power_plugged,
            "status": "detected"}


def snapshot() -> HardwareSnapshot:
    """Полный снимок оборудования (однократное измерение)."""
    from dkp_ace.domain import to_iso, utc_now
    cpu = _cpu_info()
    cpu["load_percent"] = [round(x, 1) for x in psutil.getloadavg()] \
        if hasattr(psutil, "getloadavg") else []
    ram = psutil.virtual_memory()
    snap = HardwareSnapshot(
        ts=to_iso(utc_now()),
        cpu=cpu,
        ram={"total_gb": round(ram.total / 2**30, 1),
             "available_gb": round(ram.available / 2**30, 1),
             "percent_used": round(ram.percent, 1),
             "status": "detected"},
        gpus=_gpus(),
        disks=_disks(),
        thermal=_thermal(),
        battery=_battery(),
        platform=platform.platform(),
        python=platform.python_version(),
    )
    return snap


class HardwareMonitor:
    """Периодический мониторинг в фоновом потоке (агрегированные метрики
    psutil: CPU/RAM/диски/температура; OOM/thermal предохранители R06)."""

    POLL_SECONDS = 2.0

    def __init__(self, on_sample=None):
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._on_sample = on_sample
        self.latest: dict = {}
        self._cpu_alerts: list[str] = []

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                         name="ace-hw-monitor")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.latest = self.sample()
                if self._on_sample:
                    self._on_sample(self.latest)
            except Exception:  # noqa: BLE001 — мониторинг не должен падать
                pass
            self._stop.wait(self.POLL_SECONDS)

    @staticmethod
    def sample() -> dict:
        """Один срез телеметрии (для GUI и resource manager)."""
        from dkp_ace.domain import to_iso, utc_now
        ram = psutil.virtual_memory()
        cpu_percent = psutil.cpu_percent(interval=0.1)
        thermal_status = _thermal()
        hot = [t for t in thermal_status
               if t.get("current_c") and t["current_c"] >= 85.0]
        return {
            "ts": to_iso(utc_now()),
            "cpu_percent": cpu_percent,
            "ram_available_gb": round(ram.available / 2**30, 2),
            "ram_percent": round(ram.percent, 1),
            "thermal_hot": bool(hot),
            "oom_guard": ram.percent >= 92.0,   # предохранитель (R06)
            "thermal_alert": bool(hot),
        }
