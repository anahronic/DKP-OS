# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Рендер карточки вклада в PNG (UI-слой; application остаётся без Qt — ТЗ §2)."""
from __future__ import annotations


def render_card_png(card: dict, out_path: str, width: int = 640) -> str:
    """Нарисовать карточку вклада в PNG через QImage (offscreen-capable)."""
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

    height = 360
    image = QImage(width, height, QImage.Format_ARGB32)
    image.fill(QColor("#ffffff"))
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#0f4c81"), 0))
        painter.setBrush(QColor("#0f4c81"))
        painter.drawRect(0, 0, width, 72)
        painter.setPen(QPen(QColor("#ffffff")))
        painter.setFont(QFont("DejaVu Sans", 16, QFont.Weight.Bold))
        title = card["title"][:60] + ("…" if len(card["title"]) > 60 else "")
        painter.drawText(QRect(24, 12, width - 48, 48),
                         Qt.AlignmentFlag.AlignVCenter, title)
        painter.setPen(QPen(QColor("#202020")))
        painter.setFont(QFont("DejaVu Sans", 11))
        rows = [
            f"Module: {card['module']}   Status: {card['state']}",
            f"Verified criteria: {card['verified_criteria']}/{card['total_mandatory']}",
            f"Reviews: {card['reviews']}   Roles: {', '.join(card['roles'])}",
        ]
        if "author_alias" in card:
            rows.append(f"Author: {card['author_alias']}")
        if card["ai_provenance"]:
            rows.append("AI provenance: " + "; ".join(
                f"{p['provider']}/{p['model']}" for p in card["ai_provenance"]))
        if card.get("external_ref"):
            rows.append(f"Ref: {card['external_ref']}")
        rows.append("DKP-CE contribution card — no tracking, published by human")
        y = 100
        for row in rows:
            painter.drawText(QRect(24, y, width - 48, 24),
                             Qt.AlignmentFlag.AlignVCenter, row)
            y += 28
    finally:
        painter.end()
    if not image.save(out_path, "PNG"):
        from dkp_ce.domain import DomainErrorCode, Error
        raise Error(DomainErrorCode.INTERNAL,
                    f"Не удалось сохранить PNG: {out_path}")
    return out_path
