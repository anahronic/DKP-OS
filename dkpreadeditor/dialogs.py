"""Диалоги приложения."""
import datetime as dt
import os
import time

import pymupdf as fitz
from PySide6.QtCore import Qt, QPointF, QRectF, QBuffer, QByteArray, QIODevice, QSize
from PySide6.QtGui import (QPainter, QImage, QPixmap, QColor, QPen, QFont, QFontDatabase,
                           QPainterPath, QIcon, QFontMetricsF)
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QVBoxLayout, QHBoxLayout, QFormLayout, QTabWidget,
    QWidget, QLabel, QLineEdit, QPushButton, QComboBox, QCheckBox, QSpinBox,
    QDoubleSpinBox, QFileDialog, QMessageBox, QListWidget, QListWidgetItem,
    QColorDialog, QSlider, QTextEdit, QPlainTextEdit, QGroupBox, QRadioButton,
    QTreeWidget, QTreeWidgetItem)

from . import digsig
from .utils import (signatures_dir, certificates_dir, settings, qcolor, rgb,
                    author_name, APP_NAME)
from . import theme
from .i18n import _t


def image_to_png_bytes(img: QImage) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def _to_pil(img: QImage):
    from io import BytesIO
    from PIL import Image
    return Image.open(BytesIO(image_to_png_bytes(img))).convert("RGBA")


def _from_pil(im) -> QImage:
    from io import BytesIO
    buf = BytesIO()
    im.save(buf, "PNG")
    return QImage.fromData(buf.getvalue(), "PNG")


def crop_transparent(img: QImage, pad=6) -> QImage:
    im = _to_pil(img)
    bbox = im.getchannel("A").point(lambda a: 255 if a > 10 else 0).getbbox()
    if not bbox:
        return img
    x0, y0, x1, y1 = bbox
    return img.copy(max(x0 - pad, 0), max(y0 - pad, 0),
                    min(x1 + pad, im.width) - max(x0 - pad, 0),
                    min(y1 + pad, im.height) - max(y0 - pad, 0))


def remove_white_background(img: QImage) -> QImage:
    from PIL import Image
    im = _to_pil(img)
    gray = im.convert("L")
    # чем светлее пиксель, тем прозрачнее; чисто белый — полностью прозрачен
    alpha = gray.point(lambda v: 0 if v > 215 else (255 if v < 150 else int((215 - v) * 255 / 65)))
    from PIL import ImageChops
    im.putalpha(ImageChops.multiply(alpha, im.getchannel("A")))
    return _from_pil(im)


class ColorButton(QPushButton):
    def __init__(self, color, parent=None):
        super().__init__(parent)
        self.color = QColor(color)
        self.setFixedWidth(46)
        self.clicked.connect(self.pick)
        self._refresh()

    def _refresh(self):
        self.setStyleSheet(f"background:{self.color.name()}; border:1px solid #888; min-height:18px")

    def pick(self):
        c = QColorDialog.getColor(self.color, self, _t("Цвет"))
        if c.isValid():
            self.color = c
            self._refresh()


# ============================================================ подпись от руки
class SignaturePad(QWidget):
    def __init__(self):
        super().__init__()
        self.strokes = []
        self.color = QColor("#0a2a8a")
        self.pen_width = 3.0
        self.setMinimumSize(560, 200)
        self.setCursor(Qt.CrossCursor)

    def clear(self):
        self.strokes = []
        self.update()

    def mousePressEvent(self, e):
        self.strokes.append([e.position()])
        self.update()

    def mouseMoveEvent(self, e):
        if self.strokes and e.buttons() & Qt.LeftButton:
            self.strokes[-1].append(e.position())
            self.update()

    def _path(self, scale=1.0):
        path = QPainterPath()
        for s in self.strokes:
            if not s:
                continue
            path.moveTo(s[0] * scale)
            if len(s) == 1:
                path.lineTo(s[0] * scale + QPointF(0.5, 0.5))
            for k in range(1, len(s) - 1):
                mid = (s[k] + s[k + 1]) / 2
                path.quadTo(s[k] * scale, mid * scale)
            if len(s) > 1:
                path.lineTo(s[-1] * scale)
        return path

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), Qt.white)
        p.setPen(QPen(QColor("#bbb"), 1, Qt.DashLine))
        y = self.height() * 0.72
        p.drawLine(20, int(y), self.width_px() - 20, int(y))
        p.setPen(QColor("#aaa"))
        if not self.strokes:
            p.drawText(self.rect(), Qt.AlignCenter, _t("Распишитесь здесь мышью или пером"))
        p.setPen(QPen(self.color, self.pen_width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(self._path())

    def width_px(self):
        return self.width()

    def image(self):
        if not self.strokes:
            return None
        s = 3
        img = QImage(self.width_px() * s, self.height() * s, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(self.color, self.pen_width * s, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(self._path(s))
        p.end()
        return crop_transparent(img)


class SignatureDialog(QDialog):
    """Создание подписи или инициалов: нарисовать, напечатать, загрузить картинку."""

    def __init__(self, parent=None, initials=False):
        super().__init__(parent)
        self.setWindowTitle(_t("Создать инициалы") if initials else _t("Создать подпись"))
        self.result_png = None
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)

        # --- Ввести
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        self.name_edit = QLineEdit(author_name())
        self.name_edit.setPlaceholderText(_t("Ваше имя"))
        self.font_combo = QComboBox()
        fams = set(QFontDatabase.families())
        for f in ["Segoe Script", "Segoe Print", "Ink Free", "Gabriola", "Monotype Corsiva",
                  "Brush Script MT", "Lucida Handwriting", "Comic Sans MS", "Times New Roman"]:
            if f in fams:
                self.font_combo.addItem(f)
        self.preview = QLabel()
        self.preview.setMinimumHeight(130)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet("background:white; border:1px solid #ccc")
        l1.addWidget(QLabel(_t("Текст подписи:")))
        l1.addWidget(self.name_edit)
        l1.addWidget(QLabel(_t("Стиль:")))
        l1.addWidget(self.font_combo)
        l1.addWidget(self.preview)
        self.name_edit.textChanged.connect(self._update_preview)
        self.font_combo.currentIndexChanged.connect(self._update_preview)
        self.tabs.addTab(t1, _t("Ввести"))

        # --- Нарисовать
        t2 = QWidget()
        l2 = QVBoxLayout(t2)
        self.pad = SignaturePad()
        l2.addWidget(self.pad)
        row = QHBoxLayout()
        clr = QPushButton(_t("Очистить"))
        clr.clicked.connect(self.pad.clear)
        self.pen_color = ColorButton("#0a2a8a")
        self.pen_color.clicked.connect(lambda: self._set_pad_color())
        self.pen_w = QDoubleSpinBox()
        self.pen_w.setRange(1, 10)
        self.pen_w.setValue(3)
        self.pen_w.valueChanged.connect(lambda v: (setattr(self.pad, "pen_width", v), self.pad.update()))
        row.addWidget(QLabel(_t("Цвет:")))
        row.addWidget(self.pen_color)
        row.addWidget(QLabel(_t("Толщина:")))
        row.addWidget(self.pen_w)
        row.addStretch()
        row.addWidget(clr)
        l2.addLayout(row)
        self.tabs.addTab(t2, _t("Нарисовать"))

        # --- Изображение
        t3 = QWidget()
        l3 = QVBoxLayout(t3)
        self.img_label = QLabel(_t("Изображение не выбрано"))
        self.img_label.setAlignment(Qt.AlignCenter)
        self.img_label.setMinimumHeight(160)
        self.img_label.setStyleSheet("background:white; border:1px solid #ccc")
        pick = QPushButton(_t("Выбрать изображение…"))
        pick.clicked.connect(self._pick_image)
        self.remove_bg = QCheckBox(_t("Убрать белый фон"))
        self.remove_bg.setChecked(True)
        self.remove_bg.toggled.connect(self._refresh_image)
        l3.addWidget(self.img_label)
        l3.addWidget(pick)
        l3.addWidget(self.remove_bg)
        self._src_image = None
        self.tabs.addTab(t3, _t("Изображение"))

        self.save_cb = QCheckBox(_t("Сохранить подпись для повторного использования"))
        self.save_cb.setChecked(True)
        lay.addWidget(self.save_cb)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(_t("Применить"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._update_preview()

    def _set_pad_color(self):
        self.pad.color = self.pen_color.color
        self.pad.update()

    def _typed_image(self):
        text = self.name_edit.text().strip()
        if not text:
            return None
        font = QFont(self.font_combo.currentText() or "Segoe Script", 64)
        fm = QFontMetricsF(font)
        w = int(fm.horizontalAdvance(text) + 60)
        h = int(fm.height() + 40)
        img = QImage(w, h, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setFont(font)
        p.setPen(QColor("#0a2a8a"))
        p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, text)
        p.end()
        return crop_transparent(img)

    def _update_preview(self):
        img = self._typed_image()
        if img:
            self.preview.setPixmap(QPixmap.fromImage(img).scaled(
                520, 120, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.preview.clear()

    def _pick_image(self):
        path, _ = QFileDialog.getOpenFileName(self, _t("Изображение подписи"), "",
                                              _t("Изображения (*.png *.jpg *.jpeg *.bmp *.gif)"))
        if path:
            self._src_image = QImage(path)
            self._refresh_image()

    def _processed_image(self):
        if self._src_image is None or self._src_image.isNull():
            return None
        img = self._src_image.convertToFormat(QImage.Format_ARGB32)
        if img.width() > 1600:
            img = img.scaledToWidth(1600, Qt.SmoothTransformation)
        if self.remove_bg.isChecked():
            img = crop_transparent(remove_white_background(img))
        return img

    def _refresh_image(self):
        img = self._processed_image()
        if img:
            self.img_label.setPixmap(QPixmap.fromImage(img).scaled(
                520, 150, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def accept(self):
        idx = self.tabs.currentIndex()
        img = [self._typed_image, self.pad.image, self._processed_image][idx]()
        if img is None:
            QMessageBox.warning(self, APP_NAME, _t("Подпись пуста."))
            return
        self.result_png = image_to_png_bytes(img)
        if self.save_cb.isChecked():
            path = signatures_dir() / f"sig_{int(time.time() * 1000)}.png"
            path.write_bytes(self.result_png)
        super().accept()


def saved_signatures():
    return sorted(signatures_dir().glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)


class ManageSignaturesDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Сохранённые подписи"))
        self.chosen = None
        lay = QVBoxLayout(self)
        self.list = QListWidget()
        self.list.setIconSize(QSize(220, 70))
        self.list.itemDoubleClicked.connect(lambda _: self._use())
        lay.addWidget(self.list)
        row = QHBoxLayout()
        for text, fn in ((_t("Новая…"), self._new), (_t("Удалить"), self._delete), (_t("Использовать"), self._use)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)
        self.resize(420, 380)
        self._fill()

    def _fill(self):
        self.list.clear()
        for p in saved_signatures():
            it = QListWidgetItem(QIcon(str(p)), "")
            it.setData(Qt.UserRole, str(p))
            self.list.addItem(it)

    def _new(self):
        d = SignatureDialog(self)
        if d.exec():
            self._fill()

    def _delete(self):
        it = self.list.currentItem()
        if it:
            os.remove(it.data(Qt.UserRole))
            self._fill()

    def _use(self):
        it = self.list.currentItem()
        if it:
            self.chosen = it.data(Qt.UserRole)
            self.accept()


# ============================================================ цифровой ID
class CreateCertificateDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Создать цифровое удостоверение (самоподписанное)"))
        self.path = None
        form = QFormLayout(self)
        self.cn = QLineEdit(author_name())
        self.email = QLineEdit()
        self.org = QLineEdit()
        self.country = QLineEdit("RU")
        self.country.setMaxLength(2)
        self.years = QSpinBox()
        self.years.setRange(1, 30)
        self.years.setValue(5)
        self.pw1 = QLineEdit()
        self.pw1.setEchoMode(QLineEdit.Password)
        self.pw2 = QLineEdit()
        self.pw2.setEchoMode(QLineEdit.Password)
        form.addRow(_t("Имя*:"), self.cn)
        form.addRow("E-mail:", self.email)
        form.addRow(_t("Организация:"), self.org)
        form.addRow(_t("Страна (2 буквы):"), self.country)
        form.addRow(_t("Срок действия (лет):"), self.years)
        form.addRow(_t("Пароль*:"), self.pw1)
        form.addRow(_t("Повтор пароля*:"), self.pw2)
        note = QLabel(_t("Будут созданы файлы .pfx (закрытый ключ — храните в тайне)\n"
                      "и .cer (открытый сертификат — можно отправлять получателям)."))
        note.setStyleSheet(f"color:{theme.color('muted')}")
        form.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def accept(self):
        if not self.cn.text().strip():
            QMessageBox.warning(self, APP_NAME, _t("Укажите имя."))
            return
        if not self.pw1.text() or self.pw1.text() != self.pw2.text():
            QMessageBox.warning(self, APP_NAME, _t("Пароли пусты или не совпадают."))
            return
        default = certificates_dir() / (self.cn.text().strip().replace(" ", "_") + ".pfx")
        path, _ = QFileDialog.getSaveFileName(self, _t("Сохранить цифровое удостоверение"),
                                              str(default), "PKCS#12 (*.pfx *.p12)")
        if not path:
            return
        try:
            digsig.create_self_signed_pfx(path, self.cn.text().strip(), self.email.text().strip(),
                                          self.org.text().strip(), self.country.text().strip(),
                                          self.pw1.text(), self.years.value())
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, _t(f"Ошибка создания сертификата:\n{e}"))
            return
        self.path = path
        s = settings()
        s.setValue("pfx_path", path)
        QMessageBox.information(self, APP_NAME, _t(f"Цифровое удостоверение создано:\n{path}"))
        super().accept()


class DigitalSignDialog(QDialog):
    def __init__(self, parent=None, visible=True, field_name=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Подписать цифровой подписью"))
        s = settings()
        lay = QVBoxLayout(self)
        form = QFormLayout()
        row = QHBoxLayout()
        self.pfx = QLineEdit(s.value("pfx_path", ""))
        browse = QPushButton("…")
        browse.setFixedWidth(30)
        browse.clicked.connect(self._browse)
        create = QPushButton(_t("Создать…"))
        create.clicked.connect(self._create)
        row.addWidget(self.pfx)
        row.addWidget(browse)
        row.addWidget(create)
        form.addRow(_t("Цифровое удостоверение (.pfx/.p12):"), row)
        self.pw = QLineEdit()
        self.pw.setEchoMode(QLineEdit.Password)
        form.addRow(_t("Пароль:"), self.pw)
        self.info = QLabel("")
        self.info.setStyleSheet(f"color:{theme.color('muted')}")
        self.info.setWordWrap(True)
        form.addRow(self.info)
        chk = QPushButton(_t("Проверить удостоверение"))
        chk.clicked.connect(self._check)
        form.addRow(chk)
        self.reason = QComboBox()
        self.reason.setEditable(True)
        self.reason.addItems(["", _t("Я автор этого документа"), _t("Я утверждаю этот документ"),
                              _t("Я ознакомлен(а) с документом"), _t("Согласовано")])
        self.reason.setCurrentText(s.value("sig_reason", ""))
        self.location = QLineEdit(s.value("sig_location", ""))
        self.contact = QLineEdit(s.value("sig_contact", ""))
        form.addRow(_t("Причина:"), self.reason)
        form.addRow(_t("Место:"), self.location)
        form.addRow(_t("Контакт:"), self.contact)
        self.tsa = QLineEdit(s.value("tsa_url", ""))
        self.tsa.setPlaceholderText(_t("необязательно, напр. http://timestamp.digicert.com"))
        form.addRow(_t("Сервер меток времени:"), self.tsa)
        lay.addLayout(form)

        self.appearance = QGroupBox(_t("Внешний вид"))
        al = QVBoxLayout(self.appearance)
        self.show_text = QCheckBox(_t("Показывать имя, дату и причину"))
        self.show_text.setChecked(s.value("sig_show_text", True, type=bool))
        self.use_image = QCheckBox(_t("Добавить изображение подписи"))
        self.image_combo = QComboBox()
        self.image_combo.setIconSize(QSize(120, 36))
        for p in saved_signatures():
            self.image_combo.addItem(QIcon(str(p)), "", str(p))
        self.use_image.setChecked(self.image_combo.count() > 0)
        new_img = QPushButton(_t("Создать изображение подписи…"))
        new_img.clicked.connect(self._new_image)
        al.addWidget(self.show_text)
        al.addWidget(self.use_image)
        al.addWidget(self.image_combo)
        al.addWidget(new_img)
        self.appearance.setVisible(visible)
        lay.addWidget(self.appearance)
        if field_name:
            lay.addWidget(QLabel(_t(f"Поле подписи: {field_name}")))

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(_t("Подписать"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.resize(560, 0)

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, _t("Цифровое удостоверение"),
                                              str(certificates_dir()), "PKCS#12 (*.pfx *.p12)")
        if path:
            self.pfx.setText(path)

    def _create(self):
        d = CreateCertificateDialog(self)
        if d.exec() and d.path:
            self.pfx.setText(d.path)

    def _new_image(self):
        d = SignatureDialog(self)
        if d.exec() and d.result_png:
            self.image_combo.clear()
            for p in saved_signatures():
                self.image_combo.addItem(QIcon(str(p)), "", str(p))
            self.use_image.setChecked(True)

    def _check(self):
        try:
            info = digsig.pfx_info(self.pfx.text(), self.pw.text())
        except Exception as e:
            self.info.setText(_t(f"<span style='color:#c00'>Ошибка: {e}</span>"))
            return False
        self.info.setText(_t(f"Владелец: <b>{info['name']}</b><br>Издатель: {info['issuer']}<br>"
                          f"Действует: {info['valid_from']:%d.%m.%Y} — {info['valid_to']:%d.%m.%Y}"))
        return True

    def accept(self):
        if not os.path.isfile(self.pfx.text()):
            QMessageBox.warning(self, APP_NAME, _t("Выберите файл цифрового удостоверения (.pfx) "
                                                "или создайте новый."))
            return
        if not self._check():
            QMessageBox.warning(self, APP_NAME, _t("Не удалось открыть удостоверение — проверьте пароль."))
            return
        s = settings()
        s.setValue("pfx_path", self.pfx.text())
        s.setValue("sig_reason", self.reason.currentText())
        s.setValue("sig_location", self.location.text())
        s.setValue("sig_contact", self.contact.text())
        s.setValue("tsa_url", self.tsa.text().strip())
        s.setValue("sig_show_text", self.show_text.isChecked())
        super().accept()

    def values(self):
        img = None
        if self.use_image.isChecked() and self.image_combo.currentData():
            with open(self.image_combo.currentData(), "rb") as f:
                img = f.read()
        return dict(pfx_path=self.pfx.text(), password=self.pw.text(),
                    reason=self.reason.currentText().strip(), location=self.location.text().strip(),
                    contact=self.contact.text().strip(), image_png=img,
                    show_text=self.show_text.isChecked(), tsa_url=self.tsa.text().strip())


class VerifyDialog(QDialog):
    def __init__(self, results, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Панель подписей"))
        lay = QVBoxLayout(self)
        tree = QTreeWidget()
        tree.setHeaderHidden(True)
        lay.addWidget(tree)
        if not results:
            tree.addTopLevelItem(QTreeWidgetItem([_t("В документе нет цифровых подписей.")]))
        for r in results:
            if r.get("error"):
                icon, state = "❌", _t("Подпись повреждена или недействительна")
            elif r.get("intact") and r.get("valid") and r.get("modification") == "OTHER":
                icon, state = "⚠️", _t("Подпись цела, но после подписания документ изменялся")
            elif r.get("intact") and r.get("valid") and r.get("trusted"):
                icon, state = "✅", _t("Подпись действительна")
            elif r.get("intact") and r.get("valid"):
                icon, state = "⚠️", _t("Документ не изменён, но личность подписавшего не подтверждена")
            else:
                icon, state = "❌", _t("Подпись НЕДЕЙСТВИТЕЛЬНА")
            top = QTreeWidgetItem([f"{icon} {r.get('field')}: {state}"])
            tree.addTopLevelItem(top)
            rows = []
            if r.get("signer"):
                rows.append(_t("Подписал: ") + r["signer"])
            if r.get("time"):
                rows.append(_t("Время подписи (со слов подписавшего): ") +
                            r["time"].astimezone().strftime("%d.%m.%Y %H:%M:%S"))
            if r.get("timestamp"):
                rows.append(_t("Метка времени сервера: ") + r["timestamp"].astimezone().strftime("%d.%m.%Y %H:%M:%S"))
            for k, lbl in (("reason", _t("Причина")), ("location", _t("Место")), ("contact", _t("Контакт"))):
                if r.get(k):
                    rows.append(f"{lbl}: {r[k]}")
            if "intact" in r:
                rows.append(_t("Целостность: ") + (_t("документ не изменялся после подписания")
                                               if r["intact"] else _t("ДОКУМЕНТ ИЗМЕНЁН")))
            if "trusted" in r:
                rows.append(_t("Доверие к сертификату: ") + (
                    _t("да") if r["trusted"] else _t("нет (самоподписанный или неизвестный издатель; "
                                              "добавьте .cer в доверенные)")))
            if r.get("coverage"):
                cov = {"ENTIRE_FILE": _t("весь файл"), "ENTIRE_REVISION": _t("вся ревизия (далее были допустимые изменения)")}
                rows.append(_t("Охват: ") + cov.get(r["coverage"], r["coverage"]))
            if r.get("modification"):
                mods = {"NONE": _t("нет"), "LTA_UPDATES": _t("только служебные"),
                        "FORM_FILLING": _t("заполнение форм/подписи"), "ANNOTATIONS": _t("комментарии"),
                        "OTHER": _t("есть (комментарии или иные правки после подписи)")}
                rows.append(_t("Изменения после подписи: ") + mods.get(r["modification"], r["modification"]))
            if r.get("error"):
                rows.append(_t("Ошибка: ") + r["error"])
            for t in rows:
                top.addChild(QTreeWidgetItem([t]))
            if r.get("details"):
                det = QTreeWidgetItem([_t("Технические подробности")])
                for line in r["details"].splitlines():
                    det.addChild(QTreeWidgetItem([line]))
                top.addChild(det)
            top.setExpanded(True)
        row = QHBoxLayout()
        trust = QPushButton(_t("Доверенные сертификаты…"))
        trust.clicked.connect(self._trust)
        row.addWidget(trust)
        row.addStretch()
        close = QPushButton(_t("Закрыть"))
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self.resize(720, 460)
        self.trust_changed = False

    def _trust(self):
        d = TrustedCertsDialog(self)
        d.exec()
        self.trust_changed = d.changed
        if d.changed:
            self.done(2)


def trusted_certs():
    return [p for p in settings().value("trusted_certs", [], type=list) if os.path.isfile(p)]


class TrustedCertsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Доверенные сертификаты"))
        self.changed = False
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(_t("Подписи, сделанные этими сертификатами (.cer/.pem), считаются доверенными.")))
        self.list = QListWidget()
        lay.addWidget(self.list)
        row = QHBoxLayout()
        add = QPushButton(_t("Добавить…"))
        add.clicked.connect(self._add)
        rm = QPushButton(_t("Удалить"))
        rm.clicked.connect(self._rm)
        ok = QPushButton(_t("Готово"))
        ok.clicked.connect(self.accept)
        row.addWidget(add)
        row.addWidget(rm)
        row.addStretch()
        row.addWidget(ok)
        lay.addLayout(row)
        self.list.addItems(trusted_certs())
        self.resize(520, 300)

    def _save(self):
        settings().setValue("trusted_certs", [self.list.item(i).text() for i in range(self.list.count())])
        self.changed = True

    def _add(self):
        paths, _ = QFileDialog.getOpenFileNames(self, _t("Сертификаты"), str(certificates_dir()),
                                                _t("Сертификаты (*.cer *.crt *.pem *.der)"))
        for p in paths:
            self.list.addItem(p)
        if paths:
            self._save()

    def _rm(self):
        it = self.list.currentItem()
        if it:
            self.list.takeItem(self.list.row(it))
            self._save()


# ============================================================ прочее
class PropertiesDialog(QDialog):
    def __init__(self, doc, path, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Свойства документа"))
        self.doc = doc
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs)
        md = doc.metadata or {}
        desc = QWidget()
        f = QFormLayout(desc)
        self.edits = {}
        for key, lbl in (("title", _t("Заголовок")), ("author", _t("Автор")), ("subject", _t("Тема")),
                         ("keywords", _t("Ключевые слова"))):
            e = QLineEdit(md.get(key, "") or "")
            self.edits[key] = e
            f.addRow(lbl + ":", e)
        f.addRow(_t("Создатель:"), QLabel(md.get("creator", "") or "—"))
        f.addRow(_t("Производитель PDF:"), QLabel(md.get("producer", "") or "—"))
        f.addRow(_t("Создан:"), QLabel(self._date(md.get("creationDate"))))
        f.addRow(_t("Изменён:"), QLabel(self._date(md.get("modDate"))))
        tabs.addTab(desc, _t("Описание"))
        adv = QWidget()
        f2 = QFormLayout(adv)
        f2.addRow(_t("Файл:"), QLabel(path or _t("(не сохранён)")))
        if path and os.path.exists(path):
            f2.addRow(_t("Размер:"), QLabel(_t(f"{os.path.getsize(path) / 1024:,.1f} КБ").replace(",", " ")))
        f2.addRow(_t("Версия PDF:"), QLabel(md.get("format", "") or "—"))
        f2.addRow(_t("Страниц:"), QLabel(str(len(doc))))
        if len(doc):
            r = doc[0].rect
            f2.addRow(_t("Размер страницы:"), QLabel(_t(f"{r.width / 72 * 25.4:.0f} × {r.height / 72 * 25.4:.0f} мм")))
        f2.addRow(_t("Шифрование:"), QLabel(md.get("encryption") or _t("нет")))
        f2.addRow(_t("Формы:"), QLabel(_t("да") if doc.is_form_pdf else _t("нет")))
        f2.addRow(_t("Подписи:"), QLabel(_t("есть") if doc.get_sigflags() > 0 else _t("нет")))
        tabs.addTab(adv, _t("Дополнительно"))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    @staticmethod
    def _date(s):
        if not s:
            return "—"
        try:
            s = s.replace("D:", "")
            return dt.datetime.strptime(s[:14], "%Y%m%d%H%M%S").strftime("%d.%m.%Y %H:%M:%S")
        except Exception:
            return s

    def changed_metadata(self):
        md = dict(self.doc.metadata or {})
        new = {k: e.text() for k, e in self.edits.items()}
        if all((md.get(k) or "") == v for k, v in new.items()):
            return None
        md.update(new)
        return {k: v for k, v in md.items() if k in ("title", "author", "subject", "keywords",
                                                     "creator", "producer", "creationDate", "modDate")}


class AnnotPropertiesDialog(QDialog):
    def __init__(self, annot, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Свойства комментария"))
        f = QFormLayout(self)
        colors = annot.colors or {}
        info = annot.info or {}
        self.stroke = ColorButton(qcolor(colors.get("stroke")))
        self.fill_enabled = QCheckBox(_t("Заливка"))
        self.fill_enabled.setChecked(bool(colors.get("fill")))
        self.fill = ColorButton(qcolor(colors.get("fill"), "#ffffff"))
        self.opacity = QSlider(Qt.Horizontal)
        self.opacity.setRange(10, 100)
        op = annot.opacity
        self.opacity.setValue(int((op if op is not None and 0 <= op <= 1 else 1) * 100))
        self.width_spin = QDoubleSpinBox()
        self.width_spin.setRange(0, 20)
        self.width_spin.setValue((annot.border or {}).get("width") or 1)
        self.author = QLineEdit(info.get("title", ""))
        self.content = QPlainTextEdit(info.get("content", ""))
        self.content.setFixedHeight(90)
        f.addRow(_t("Тип:"), QLabel(annot.type[1]))
        f.addRow(_t("Цвет:"), self.stroke)
        row = QHBoxLayout()
        row.addWidget(self.fill_enabled)
        row.addWidget(self.fill)
        f.addRow(row)
        f.addRow(_t("Непрозрачность:"), self.opacity)
        f.addRow(_t("Толщина линии:"), self.width_spin)
        f.addRow(_t("Автор:"), self.author)
        f.addRow(_t("Текст/комментарий:"), self.content)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def apply(self, annot):
        t = annot.type[0]
        if t != fitz.PDF_ANNOT_STAMP:
            try:
                annot.set_colors(stroke=rgb(self.stroke.color),
                                 fill=rgb(self.fill.color) if self.fill_enabled.isChecked() else None)
            except Exception:
                pass
            if t not in (fitz.PDF_ANNOT_HIGHLIGHT, fitz.PDF_ANNOT_TEXT):
                try:
                    annot.set_border(width=self.width_spin.value())
                except Exception:
                    pass
        annot.set_opacity(self.opacity.value() / 100)
        annot.set_info(title=self.author.text(), content=self.content.toPlainText())
        if t == fitz.PDF_ANNOT_FREE_TEXT:
            annot.update(text_color=rgb(self.stroke.color),
                         fill_color=rgb(self.fill.color) if self.fill_enabled.isChecked() else None)
        elif t != fitz.PDF_ANNOT_STAMP:
            annot.update()


class ProtectDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Защитить паролем"))
        f = QFormLayout(self)
        self.user = QLineEdit()
        self.user.setEchoMode(QLineEdit.Password)
        self.user2 = QLineEdit()
        self.user2.setEchoMode(QLineEdit.Password)
        self.owner = QLineEdit()
        self.owner.setEchoMode(QLineEdit.Password)
        self.allow_print = QCheckBox(_t("Разрешить печать"))
        self.allow_print.setChecked(True)
        self.allow_copy = QCheckBox(_t("Разрешить копирование текста"))
        self.allow_copy.setChecked(True)
        self.allow_edit = QCheckBox(_t("Разрешить изменения и комментарии"))
        f.addRow(_t("Пароль на открытие:"), self.user)
        f.addRow(_t("Повтор:"), self.user2)
        f.addRow(_t("Пароль владельца (права):"), self.owner)
        f.addRow(self.allow_print)
        f.addRow(self.allow_copy)
        f.addRow(self.allow_edit)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def accept(self):
        if self.user.text() != self.user2.text():
            QMessageBox.warning(self, APP_NAME, _t("Пароли не совпадают."))
            return
        if not self.user.text() and not self.owner.text():
            QMessageBox.warning(self, APP_NAME, _t("Задайте хотя бы один пароль."))
            return
        super().accept()

    def permissions(self):
        perm = fitz.PDF_PERM_ACCESSIBILITY
        if self.allow_print.isChecked():
            perm |= fitz.PDF_PERM_PRINT | fitz.PDF_PERM_PRINT_HQ
        if self.allow_copy.isChecked():
            perm |= fitz.PDF_PERM_COPY
        if self.allow_edit.isChecked():
            perm |= fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ANNOTATE | fitz.PDF_PERM_FORM | fitz.PDF_PERM_ASSEMBLE
        return perm


class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Настройки"))
        s = settings()
        f = QFormLayout(self)
        self.author = QLineEdit(author_name())
        self.zoom = QComboBox()
        self.zoom.addItems([_t("По ширине"), _t("Страница целиком"), "100%"])
        self.zoom.setCurrentText(s.value("default_zoom", _t("По ширине")))
        self.restore = QCheckBox(_t("Открывать документ на последней просмотренной странице"))
        self.restore.setChecked(s.value("restore_page", True, type=bool))
        f.addRow(_t("Имя автора комментариев:"), self.author)
        f.addRow(_t("Масштаб при открытии:"), self.zoom)
        f.addRow(self.restore)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def accept(self):
        s = settings()
        s.setValue("author", self.author.text().strip() or author_name())
        s.setValue("default_zoom", self.zoom.currentText())
        s.setValue("restore_page", self.restore.isChecked())
        super().accept()


class ExportImagesDialog(QDialog):
    def __init__(self, count, current, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Экспорт страниц в изображения"))
        f = QFormLayout(self)
        self.range = QLineEdit(f"1-{count}")
        self.dpi = QSpinBox()
        self.dpi.setRange(36, 600)
        self.dpi.setValue(150)
        self.fmt = QComboBox()
        self.fmt.addItems(["png", "jpg"])
        f.addRow(_t("Страницы:"), self.range)
        f.addRow(_t("Разрешение (DPI):"), self.dpi)
        f.addRow(_t("Формат:"), self.fmt)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)


class ShortcutsDialog(QDialog):
    TEXT = _t("""<table cellpadding=3>
<tr><td><b>Ctrl+O</b></td><td>Открыть</td><td><b>Ctrl+S</b></td><td>Сохранить</td></tr>
<tr><td><b>Ctrl+P</b></td><td>Печать</td><td><b>Ctrl+W</b></td><td>Закрыть вкладку</td></tr>
<tr><td><b>Ctrl+F</b></td><td>Поиск</td><td><b>F3 / Shift+F3</b></td><td>Следующее / предыдущее</td></tr>
<tr><td><b>Ctrl+Z / Ctrl+Y</b></td><td>Отменить / повторить</td><td><b>Ctrl+C</b></td><td>Копировать текст</td></tr>
<tr><td><b>Ctrl + колесо</b></td><td>Масштаб</td><td><b>Ctrl+0/1/2</b></td><td>100% / страница / ширина</td></tr>
<tr><td><b>Ctrl+Shift+N</b></td><td>Перейти к странице</td><td><b>Home / End</b></td><td>Первая / последняя</td></tr>
<tr><td><b>F4</b></td><td>Боковая панель</td><td><b>F11</b></td><td>Полный экран</td></tr>
<tr><td><b>Ctrl+L</b></td><td>Режим чтения/презентации</td><td><b>Ctrl+D</b></td><td>Свойства</td></tr>
<tr><td><b>H</b></td><td>Рука</td><td><b>V</b></td><td>Выделение текста</td></tr>
<tr><td><b>Del</b></td><td>Удалить комментарий</td><td><b>Esc</b></td><td>Отмена инструмента</td></tr>
<tr><td colspan=4><br><b>Документы (Word, ODT, RTF, книги)</b></td></tr>
<tr><td><b>Ctrl+N</b></td><td>Новый документ</td><td><b>Ctrl+Shift+T</b></td><td>Новый текстовый файл</td></tr>
<tr><td><b>Ctrl+B / I / U</b></td><td>Жирный / курсив / подчёркнутый</td><td><b>Ctrl+H</b></td><td>Найти и заменить</td></tr>
<tr><td><b>Ctrl+L / E / R / J</b></td><td>Выравнивание</td><td><b>Ctrl+Shift+L</b></td><td>Маркированный список</td></tr>
<tr><td><b>Ctrl+M / Ctrl+Shift+M</b></td><td>Отступ + / −</td><td><b>Ctrl+K</b></td><td>Ссылка</td></tr>
<tr><td><b>Ctrl+] / Ctrl+[</b></td><td>Шрифт больше / меньше</td><td><b>Ctrl+Enter</b></td><td>Разрыв страницы / новая глава</td></tr>
<tr><td><b>Ctrl+Space</b></td><td>Очистить формат</td><td><b>Ctrl + щелчок</b></td><td>Открыть ссылку</td></tr>
<tr><td><b>Ctrl+2 / Ctrl+3</b></td><td>Лист по ширине / во всю ширину</td><td><b>F11</b></td><td>Чтение на весь экран</td></tr>
<tr><td colspan=4><br><b>LaTeX</b></td></tr>
<tr><td><b>F5 / Ctrl+Enter</b></td><td>Компилировать</td><td><b>Ctrl+Space</b></td><td>Автодополнение</td></tr>
<tr><td><b>Ctrl+/</b></td><td>Закомментировать</td><td><b>Tab / Shift+Tab</b></td><td>Отступ строк</td></tr>
<tr><td><b>Ctrl+Shift+J</b></td><td>Строка → PDF</td><td><b>Двойной щелчок в PDF</b></td><td>PDF → строка</td></tr>
<tr><td colspan=4><br><b>Электронные книги</b></td></tr>
<tr><td><b>→ / PgDn / Пробел</b></td><td>Следующая страница</td><td><b>← / PgUp</b></td><td>Предыдущая</td></tr>
<tr><td><b>Ctrl + колесо, Ctrl +/−</b></td><td>Размер шрифта</td><td><b>Щелчок у края</b></td><td>Листать</td></tr>
</table>""")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Горячие клавиши"))
        lay = QVBoxLayout(self)
        lbl = QLabel(self.TEXT)
        lay.addWidget(lbl)
        bb = QDialogButtonBox(QDialogButtonBox.Ok)
        bb.accepted.connect(self.accept)
        lay.addWidget(bb)
