# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AT-25 (GUI part): the DKP Audio Studio panel at 100, 150 and 200 % display scaling and with the keyboard only.
Each scale runs in its own process (``QT_SCALE_FACTOR`` is read when Qt starts), offscreen, in Russian, English and
Hebrew (right to left). Required on every tab: no button or label whose text is cut (the widget is at least as wide
as its text), every button and input reachable with Tab (the focus chain of the tab visits them all), the panel
renders (grab) without errors."""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHILD = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
from PySide6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QLabel, QLineEdit,
                               QTabWidget, QWidget)
from PySide6.QtCore import Qt
app = QApplication([])
from dkpreadeditor import i18n
i18n._lang, i18n._tables = sys.argv[2], None
if sys.argv[2] == "he":
    app.setLayoutDirection(Qt.RightToLeft)
from dkpreadeditor.core.commands import CommandRegistry
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.shell.audio_panel import AudioPanel
p = AudioPanel(None, CommandRegistry(EventBus()), None)
p.timer.stop()
p.resize(1100, 760)
p.show()
app.processEvents()
out = {"scale": os.environ.get("QT_SCALE_FACTOR"), "lang": sys.argv[2], "cut": [], "unreachable": [], "tabs": 0}
for i in range(p.tabs.count()):
    p.tabs.setCurrentIndex(i)
    app.processEvents()
    page = p.tabs.widget(i)
    for w in page.findChildren(QAbstractButton) + page.findChildren(QLabel):
        if not w.isVisible() or not w.text() or (isinstance(w, QLabel) and w.wordWrap()):
            continue
        need = w.fontMetrics().horizontalAdvance(w.text().replace("&", ""))
        if w.width() + 2 < need:
            out["cut"].append([p.tabs.tabText(i), w.text(), w.width(), need])
    ctrls = [w for w in page.findChildren(QWidget)
             if isinstance(w, (QAbstractButton, QComboBox, QLineEdit, QAbstractSpinBox)) and w.isVisible()
             and w.isEnabled() and w.focusPolicy() & Qt.TabFocus
             and not isinstance(w.parentWidget(), (QAbstractSpinBox, QComboBox))]   # inner editor of a field
    first = ctrls[0] if ctrls else None
    seen = set()
    if first is not None:
        first.setFocus(Qt.TabFocusReason)
        app.processEvents()
        for _ in range(len(ctrls) * 3 + 20):
            fw = app.focusWidget()
            if fw is not None:
                seen.add(id(fw))
            p.focusNextChild()
            app.processEvents()
    for w in ctrls:
        if id(w) not in seen and not any(id(c) in seen for c in w.findChildren(QWidget)):
            out["unreachable"].append([p.tabs.tabText(i), type(w).__name__, getattr(w, "text", lambda: "")()])
    out["tabs"] += 1
img = p.grab()
out["grab"] = [img.width(), img.height()]
print(json.dumps(out, ensure_ascii=False))
'''


@pytest.mark.parametrize("scale", ["1", "1.5", "2"])
@pytest.mark.parametrize("lang", ["ru", "en", "he"])
def test_panel_at_display_scale_and_with_the_keyboard(scale, lang, tmp_path):
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=scale, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, str(script), ROOT, lang], capture_output=True, text=True, encoding="utf-8",
                       env=env, timeout=120)
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["tabs"] == 7 and out["grab"][0] > 0
    assert out["cut"] == [], out["cut"][:10]
    assert out["unreachable"] == [], out["unreachable"][:10]
