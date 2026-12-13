# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.qtutil — растеризация средствами Qt (QPainter на QImage) и обмен с numpy.

Рисование на ``QImage`` допустимо и вне потока интерфейса; для шрифтов нужен экземпляр приложения Qt —
в DKP OS он уже есть, отдельно (CLI, тесты, изолированный процесс) создаётся с платформой ``offscreen``.
"""
from __future__ import annotations

import os

import numpy as np


def ensure_app():
    from PySide6 import QtWidgets
    app = QtWidgets.QApplication.instance()
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QtWidgets.QApplication(["dkpgraphics"])
    return app


def new_image(w: int, h: int):
    from PySide6 import QtCore, QtGui
    img = QtGui.QImage(max(1, int(w)), max(1, int(h)), QtGui.QImage.Format.Format_RGBA8888_Premultiplied)
    img.fill(QtCore.Qt.GlobalColor.transparent)
    return img


def image_to_rgba(img) -> np.ndarray:
    """QImage -> float32 RGBA [0,1] с прямой альфой (straight alpha)."""
    from PySide6 import QtGui
    if img.format() != QtGui.QImage.Format.Format_RGBA8888_Premultiplied:
        img = img.convertToFormat(QtGui.QImage.Format.Format_RGBA8888_Premultiplied)
    w, h = img.width(), img.height()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=img.sizeInBytes()).reshape(h, img.bytesPerLine())
    pre = buf[:, :w * 4].reshape(h, w, 4).astype(np.float32) / 255.0
    a = pre[..., 3:4]
    with np.errstate(divide="ignore", invalid="ignore"):
        rgb = np.where(a > 0, pre[..., :3] / np.maximum(a, 1e-12), 0.0)
    return np.concatenate([np.clip(rgb, 0, 1), a], axis=-1).astype(np.float32)


def qcolor(rgba):
    from PySide6 import QtGui
    r, g, b, a = (list(rgba) + [1.0])[:4]
    c = QtGui.QColor()
    c.setRgbF(min(1, max(0, r)), min(1, max(0, g)), min(1, max(0, b)), min(1, max(0, a)))
    return c
