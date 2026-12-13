"""R1.4: PSD-разделение + независимый читатель на проекте с текстом,
маской и двумя растровыми слоями."""
import os

import numpy as np
import pytest

from dkpgraphics.core.document import Document, Layer
from dkpgraphics.core.text import make_text_payload
from dkpgraphics.io import exchange
from dkpgraphics.io.native import save_document


def _project(tmpdir):
    """Проект: 2 растровых слоя + текст + слой с маской."""
    doc = Document(160, 120, name="PSD-split-test", dpi=300)
    bg = doc.new_raster("Фон")
    bg.pixels[..., :3] = 0.2
    bg.pixels[..., 3] = 1.0
    art = doc.new_raster("Арт")
    yy, xx = np.mgrid[0:120, 0:160]
    art.pixels[..., 0] = 0.9
    art.pixels[..., 3] = ((xx - 80) ** 2 + (yy - 60) ** 2) < 40 ** 2
    masked = doc.new_raster("Маскированный")
    masked.pixels[..., 2] = 1.0
    masked.pixels[..., 3] = 1.0
    masked.mask = np.zeros((120, 160), dtype=np.float32)
    masked.mask[30:90, 30:90] = 1.0
    txt = Layer(layer_id="L-t", kind="text", name="עברית+русский",
                payload=make_text_payload("שלום мир", size=24,
                                          color=(1, 1, 1, 1)))
    txt.offset_x, txt.offset_y = 8, 8
    doc.add_layer(txt)
    return doc


class TestPSDSplit:
    def test_project_shape(self, tmp_path):
        doc = _project(tmp_path)
        kinds = [l.kind for l in doc.layers if l.kind != "group_end"]
        assert kinds.count("raster") == 3   # 2 растровых + маскированный
        assert "text" in kinds
        assert doc.layers[2].mask is not None

    def test_flat_export_independent_reader(self, tmp_path):
        """PSD-FLAT: композит, проверенный НЕЗАВИСИМЫМ читателем
        (psd-tools открывает и растеризует наш writer)."""
        from dkpgraphics.core.compositor import render_u8
        doc = _project(tmp_path)
        expected = render_u8(doc)
        rep = exchange.export_psd(doc, str(tmp_path / "flat.psd"))
        assert os.path.getsize(rep["path"]) > 1000
        assert "layer structure" in rep["loss_of_editability"][0]
        from psd_tools import PSDImage
        psd = PSDImage.open(rep["path"])          # независимый читатель
        got = np.asarray(psd.composite().convert("RGBA"))
        # композит совпадает с рендером документа (допуск сжатия)
        assert np.abs(got[..., :3].astype(int) -
                      expected[..., :3].astype(int)).mean() < 3.0
        assert psd.size == (160, 120)

    def test_import_layers_independent_reader(self, tmp_path):
        """PSD-IMP: наш проект → композитный PSD (writer) → импорт
        слоёв через psd-tools — круглый цикл с двумя независимыми
        кодеками; отчёт импорта фиксирует утраты честно."""
        doc = _project(tmp_path)
        rep = exchange.export_psd(doc, str(tmp_path / "src.psd"))
        # импорт плоского файла: фолбэк-композит + честный отчёт
        d2, rep2 = exchange.import_psd(rep["path"])
        assert d2.width == 160 and d2.height == 120
        assert rep2["layers"] == 0                    # слоёв в файле нет
        assert "flattened composite only" in rep2["non_editable"]

    def test_editable_export_via_ora(self, tmp_path):
        """Редактируемый обменный путь: ORA сохраняет структуру
        (проверено независимым ORA-ридером — PIL/zip в import_ora)."""
        doc = _project(tmp_path)
        exchange.export_ora(doc, str(tmp_path / "edit.ora"))
        d2 = exchange.import_ora(str(tmp_path / "edit.ora"))
        assert d2.width == 160 and d2.height == 120
        assert len(d2.layers) >= 3
        names = [l.name for l in d2.layers]
        assert "Фон" in names and "Маскированный" in names
        masked = d2.layers[names.index("Маскированный")]
        assert masked.mask is not None

    def test_lossy_report_before_export(self, tmp_path):
        """До экспорта с потерями пользователь видит перечень
        утрачиваемых свойств (R1.4)."""
        from dkpgraphics.adapters.dkpos_tab import get_lossy_report
        doc = _project(tmp_path)
        rep = get_lossy_report("jpg", doc)
        assert "прозрачность" in rep["losses"][0]
        assert any("слоёв" in s for s in rep["structure"])
        rep_png = get_lossy_report("png", doc)
        assert rep_png["losses"] == []      # png без потерь цвета
        assert rep_png["structure"]         # но структура сливается
