# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1.4 (поставщик) -> DKP OS S-30 C6, GS-04, U06: послойный PSD и ORA с независимой проверкой.

Поставщик записывал в PSD только плоский композит (отчёт честно говорил об этом). DKP OS пишет PSD послойно
(psd-tools 1.27), а проверяет **независимым читателем** psd-tools: число, порядок и имена слоёв, видимость,
прозрачность, режимы, маски, пиксели каждого слоя и композит. Регрессии найденных дефектов: импорт терял режимы
смешивания и пиксели скрытых слоёв; ORA с группами записывался с неверным порядком тегов."""
import xml.etree.ElementTree as ET
import zipfile

import numpy as np
import pytest

from dkpgraphics.core.compositor import render_u8
from dkpgraphics.core.document import Document, Layer
from dkpgraphics.core.text import make_text_payload
from dkpgraphics.io import exchange
from dkpgraphics.io.layered import loss_report, read_psd


def _project():
    """Проект: фон, круг, слой с маской (умножение, 60 %), скрытый слой, текст."""
    doc = Document(160, 120, name="PSD-split-test", dpi=300)
    bg = doc.new_raster("Фон")
    bg.pixels[...] = np.array([0.2, 0.2, 0.2, 1.0], np.float32)
    art = doc.new_raster("Арт")
    yy, xx = np.mgrid[0:120, 0:160]
    circle = np.zeros((120, 160, 4), np.float32)
    circle[..., 0] = 0.9
    circle[..., 3] = (((xx - 80) ** 2 + (yy - 60) ** 2) < 40 ** 2).astype(np.float32)
    art.pixels = circle
    masked = doc.new_raster("Маскированный")
    blue = np.zeros((120, 160, 4), np.float32)
    blue[..., 2], blue[..., 3] = 1.0, 1.0
    masked.pixels = blue
    masked.mask = np.zeros((120, 160), dtype=np.float32)
    masked.mask[30:90, 30:90] = 1.0
    masked.blend, masked.opacity = "multiply", 0.6
    hidden = doc.new_raster("Скрытый")
    green = np.zeros((120, 160, 4), np.float32)
    green[10:20, 10:40, 1], green[10:20, 10:40, 3] = 1.0, 1.0
    hidden.pixels = green
    hidden.visible = False
    txt = Layer(layer_id="L-t", kind="text", name="עברית+русский",
                payload=make_text_payload("שלום мир", size=24, color=(1, 1, 1, 1)))
    txt.offset_x, txt.offset_y = 8, 8
    doc.add_layer(txt)
    return doc


class TestPSDLayered:
    def test_layers_verified_by_independent_reader(self, tmp_path):
        from psd_tools import PSDImage
        doc = _project()
        rep = exchange.export_psd(doc, str(tmp_path / "layers.psd"))
        assert rep["layers"] == 5 and rep["masks"] == 1
        psd = PSDImage.open(rep["path"])                       # независимый читатель
        names = [l.name for l in psd]
        assert names == ["Фон", "Арт", "Маскированный", "Скрытый", "עברית+русский"]   # порядок снизу вверх
        by = {l.name: l for l in psd}
        assert by["Скрытый"].visible is False and by["Фон"].visible is True
        assert by["Маскированный"].blend_mode.name == "MULTIPLY"
        assert by["Маскированный"].opacity == round(0.6 * 255)
        assert by["Маскированный"].has_mask()
        # пиксели слоя (по его рамке) совпадают с исходными
        art = by["Арт"]
        got = np.asarray(art.topil().convert("RGBA")).astype(int)
        exp = (np.clip(doc.layers[1].pixels[art.top:art.bottom, art.left:art.right], 0, 1) * 255 + 0.5).astype(int)
        assert got.shape == exp.shape and np.abs(got - exp).max() <= 1
        hid = by["Скрытый"]
        assert (hid.left, hid.top, hid.right, hid.bottom) == (10, 10, 40, 20)   # скрытый слой — с пикселями
        # композит «максимальной совместимости» = рендер документа
        comp = np.asarray(psd.composite().convert("RGBA")).astype(int)
        assert np.abs(comp[..., :3] - render_u8(doc)[..., :3].astype(int)).mean() < 2.0

    def test_roundtrip_back_into_document(self, tmp_path):
        doc = _project()
        path = str(tmp_path / "rt.psd")
        exchange.export_psd(doc, path)
        d2 = read_psd(path)
        assert [l.name for l in d2.layers] == [l.name for l in doc.layers]
        m = d2.layers[2]
        assert (m.blend, round(m.opacity, 2), m.mask is not None) == ("multiply", 0.6, True)
        assert m.mask[60, 60] == 1.0 and m.mask[5, 5] == 0.0
        assert d2.layers[3].visible is False and np.asarray(d2.layers[3].pixels)[5, 5, 1] == 1.0
        diff = np.abs(render_u8(d2).astype(int) - render_u8(doc).astype(int))
        assert diff.mean() < 1.0 and diff.max() <= 3

    def test_import_keeps_blend_and_hidden_pixels_regression(self, tmp_path):
        """Дефект поставщика: импорт сравнивал ``str(BlendMode.MULTIPLY)`` со словарём (режим всегда «обычный»)
        и брал композит слоя — у скрытого слоя он пуст."""
        doc = _project()
        path = str(tmp_path / "imp.psd")
        exchange.export_psd(doc, path)
        d2, rep = exchange.import_psd(path)
        assert d2.layers[2].blend == "multiply"
        assert np.asarray(d2.layers[3].pixels).any()
        assert rep["layers"] == 5

    def test_loss_report_before_writing(self):
        doc = _project()
        psd = loss_report(doc, "psd")["losses"]
        assert any("текст" in x for x in psd) and any("история" in x for x in psd)
        jpg = loss_report(doc, "jpg")["losses"]
        assert any("прозрачность" in x for x in jpg) and any("слои" in x for x in jpg)
        assert loss_report(doc, "dkpg")["losses"] == []


class TestORA:
    def test_editable_export_via_ora_with_groups(self, tmp_path):
        """ORA: структура и группы (прежде теги ``</stack>`` шли раньше ``<stack>`` — неверный XML)."""
        doc = _project()
        g = Layer(layer_id="G", kind="group", name="Группа")
        end = Layer(layer_id="G-e", kind="group_end", name="Группа (конец)")
        doc.add_layer(g, 1)
        doc.add_layer(end, 3)
        path = str(tmp_path / "edit.ora")
        exchange.export_ora(doc, path)
        with zipfile.ZipFile(path) as z:
            assert z.namelist()[0] == "mimetype" and z.read("mimetype") == b"image/openraster"
            root = ET.fromstring(z.read("stack.xml"))                     # корректный XML
        stacks = root.findall(".//stack/stack")
        assert len(stacks) == 1 and stacks[0].get("name") == "Группа"
        assert [x.get("name") for x in stacks[0].findall("layer")] == ["Арт"]
        d2 = exchange.import_ora(path)
        names = [l.name for l in d2.layers]
        assert "Фон" in names and "Маскированный" in names and "Группа" in names
        masked = d2.layers[names.index("Маскированный")]
        assert masked.mask is not None and masked.blend == "multiply"
