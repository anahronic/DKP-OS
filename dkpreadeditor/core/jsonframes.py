# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Кадры JSON с заголовком ``Content-Length`` — общий транспорт LSP и DAP (stdio серверов языков и
адаптеров отладки). Без Qt: чтение и запись байтов — у вызывающего."""
from __future__ import annotations

import json

MAX_FRAME = 64 * 1024 * 1024    # защита от повреждённого заголовка с огромной длиной


def encode(msg: dict) -> bytes:
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


class FrameReader:
    """Собирает сообщения из потока: кадры приходят частями и по нескольку. Повреждённый заголовок
    отбрасывается, тело, не являющееся объектом JSON, пропускается."""

    def __init__(self):
        self.buf = b""

    def feed(self, data: bytes) -> list[dict]:
        self.buf += data
        out = []
        while True:
            head_end = self.buf.find(b"\r\n\r\n")
            if head_end < 0:
                return out
            length = None
            for line in self.buf[:head_end].split(b"\r\n"):
                name, _, value = line.partition(b":")
                if name.strip().lower() == b"content-length":
                    try:
                        length = int(value.strip())
                    except ValueError:
                        length = None
            if length is None or not 0 <= length <= MAX_FRAME:
                self.buf = self.buf[head_end + 4:]
                continue
            start = head_end + 4
            if len(self.buf) < start + length:
                return out
            body, self.buf = self.buf[start:start + length], self.buf[start + length:]
            try:
                msg = json.loads(body.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(msg, dict):
                out.append(msg)
