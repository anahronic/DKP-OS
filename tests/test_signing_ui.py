# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Окно «Доверенные издатели» (служба signing, D-083): ключ добавляет только пользователь из подписанного
пакета после сверки отпечатка; отказ от подтверждения ничего не меняет; неподписанный пакет не добавляет
ключ; удаление снимает доверие."""
import io
import zipfile

import pytest

from dkpreadeditor.core import signing as G
from dkpreadeditor.core.commands import REGISTRY
from dkpreadeditor.shell import signing_ui


def package() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("skill.json", "{}")
    return buf.getvalue()


@pytest.fixture
def trust(main_window, tmp_path, monkeypatch):
    t = G.TrustStore(tmp_path / "signing" / "trusted.json", audit=main_window.core.audit)
    monkeypatch.setattr(main_window.core, "trust", t)
    return t


def test_trust_is_added_only_after_user_confirms_and_can_be_removed(main_window, trust, tmp_path, monkeypatch,
                                                                    dialogs):
    raw = G.generate_private_key()
    signed = tmp_path / "signed.zip"
    signed.write_bytes(G.sign_bytes(package(), raw, "Издатель из пакета", "dkp-ace.skill"))
    unsigned = tmp_path / "unsigned.zip"
    unsigned.write_bytes(package())
    seen = []
    answers = iter([None, "Проверенный издатель"])
    monkeypatch.setattr(signing_ui, "confirm_trust", lambda parent, info: seen.append(info) or next(answers))
    REGISTRY.execute("signing.trust")
    dlg = main_window._trust_dlg
    assert dlg.table.rowCount() == 0 and not dlg.buttons["remove"].isEnabled()
    assert dlg.add_from_package(str(signed)) is None and trust.list() == []        # пользователь отказался
    assert seen[0]["publisher"] == "Издатель из пакета" and seen[0]["scope"] == "dkp-ace.skill"
    assert seen[0]["fingerprint"] == G.fingerprint(G.public_key_of(raw))
    entry = dlg.add_from_package(str(signed))
    assert entry["publisher"] == "Проверенный издатель" and entry["scopes"] == ["dkp-ace.skill"]
    assert dlg.table.rowCount() == 1 and dlg.table.item(0, 1).text() == entry["key_id"]
    assert dlg.add_from_package(str(unsigned)) is None and len(trust.list()) == 1     # не подписан
    dlg.table.selectRow(0)
    assert dlg.remove() and trust.list() == [] and dlg.table.rowCount() == 0
    ops = [r.operation for r in main_window.core.audit.query()]
    assert "signing.trust.add" in ops and "signing.trust.remove" in ops
