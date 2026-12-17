# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""UI (Qt offscreen): окно, панели, инструменты, undo, экспорт."""
import os

import pytest

pytest.importorskip("PySide6")


@pytest.fixture(scope="module")
def qapp():
    from PySide6 import QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


@pytest.fixture
def studio(qapp):
    from dkpgraphics.studio.app import GraphicsStudio
    win = GraphicsStudio()
    yield win
    win.close()


class TestMainWindow:
    def test_window_builds(self, studio):
        assert studio.windowTitle().startswith("DKP Graphics")
        assert studio.doc.width == 1024

    def test_tools_registered(self, studio):
        assert studio.tool == "brush"
        studio.set_tool("wand")
        assert studio.tool == "wand"

    def test_brush_stroke_paints_and_undo(self, studio):
        studio.set_tool("brush")
        studio.tool_down((100, 100), pressure=0.8, tilt=0.1)
        for i in range(15):
            studio.tool_move((100 + i * 10, 100 + (i % 4) * 5),
                              pressure=0.5 + 0.02 * i)
        studio.tool_up()
        assert len(studio.engine.undo_stack) == 1
        assert studio.doc.layers[0].pixels[..., 3].max() > 0.05
        studio.undo()
        assert studio.doc.layers[0].pixels[..., 3].max() == \
            pytest.approx(0.0)

    def test_eraser_stroke(self, studio):
        from dkpgraphics.core.commands import EditEngine
        lid = studio.doc.layers[0].layer_id
        studio.engine.fill_selection(lid, (1, 0, 0))
        studio.set_tool("eraser")
        studio.tool_down((512, 384), pressure=1.0)
        studio.tool_move((540, 384), pressure=1.0)
        studio.tool_up()
        assert studio.doc.layers[0].pixels[..., 3][384, 512] < 0.99

    def test_shape_tool_creates_vector_layer(self, studio):
        studio.set_tool("ellipse")
        studio.tool_down((100, 100))
        studio.tool_move((200, 200))
        studio.tool_up()
        vec = [l for l in studio.doc.layers if l.kind == "vector"]
        assert len(vec) == 1

    def test_lasso_selection(self, studio):
        studio.set_tool("lasso")
        studio.tool_down((100, 100))
        for i in range(12):
            studio.tool_move((100 + i * 20, 100 + (i % 3) * 30))
        studio.tool_up()
        assert studio.selection and studio.selection.area > 0

    def test_wand_selection(self, studio):
        lid = studio.doc.layers[0].layer_id
        studio.engine.fill_selection(lid, (0.1, 0.1, 0.1))
        studio.set_tool("wand")
        studio.tool_down((512, 384))
        assert studio.selection and studio.selection.area > 1000

    def test_layers_panel_reflects_document(self, studio):
        studio.add_layer()
        names = [studio.layers_panel.list.item(i).text()
                 for i in range(studio.layers_panel.list.count())]
        assert any("Слой" in n for n in names)

    def test_timeline_frames(self, studio):
        studio.timeline.add_frame()
        studio.timeline.add_frame()
        assert studio.doc.animation["frame_count"] == 3

    def test_theme_toggle(self, studio):
        studio.apply_theme(False)
        studio.apply_theme(True)

    def test_grid_toggle(self, studio):
        studio.toggle_grid()
        assert studio.canvas.show_grid is True
        studio.toggle_grid()

    def test_screenshot_export(self, studio, tmp_path):
        from dkpgraphics.io.raster import save_image
        out = str(tmp_path / "ui.png")
        save_image(studio.render_visible(), out)
        assert os.path.getsize(out) > 100
        pix = studio.grab()
        assert pix.width() > 0

    def test_dkpos_manifest(self, studio):
        from dkpgraphics.adapters import dkpos
        m = dkpos.studio_manifest()
        assert "dkpg" in m["formats"] and m["self_sufficient"]
