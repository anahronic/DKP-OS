# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Главное окно DKPReadEditor."""
import os
import time

from PySide6.QtCore import Qt, QSize, QTimer, QLocale
from PySide6.QtGui import QAction, QActionGroup, QKeySequence, QIcon, QImage, QPixmap, QIntValidator
from PySide6.QtWidgets import (
    QMainWindow, QTabWidget, QStackedWidget, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QListWidget, QFileDialog, QMessageBox, QInputDialog, QToolBar, QComboBox,
    QLineEdit, QToolButton, QMenu, QSpinBox, QDoubleSpinBox, QCheckBox,
    QApplication, QStyle, QSizePolicy, QDialog)

from . import officeio, bookio
from .canvas import Tool
from .doctab import DocumentTab
from .texttab import TextDocTab
from .booktab import BookTab
from .latextab import LatexTab
from .dialogs import (SignatureDialog, ManageSignaturesDialog, CreateCertificateDialog, ShortcutsDialog,
                      ColorButton, saved_signatures)
from .utils import APP_NAME, APP_VERSION, settings, license_notice_html
from . import theme, history
from .toolbars import REGISTRY
from .prefs import PreferencesDialog
from .i18n import _t
from .core.handlers import REGISTRY as HANDLERS, HandlerFailure
from .core.events import BUS
from .core.tasks import TASKS
from .core.tabs import capabilities as tab_capabilities, tab_info
from .core.commands import REGISTRY as COMMANDS
from .shell.commands_ui import bind, ensure_command, register_contexts
from .shell.workspace import Workspace
from .shell.devspace import DevWorkspace
from .shell.contextual import ContextualToolbars
from .shell.autosave_ui import AutoSaveController
from .shell.diskwatch import DiskWatcher
from .shell.host import init_core_services
from .core.autosave import AutoSaveResult, DRAFTED, SAVED, SKIPPED, FAILED
from .studios import register_builtin
from .studios.pdf import PdfStudio
from .studios.code import CodeStudio
from .studios.terminal import TerminalStudio
from .agents import AgentStudio
from .studios.git import GitStudio
from .studios.debug import DebugStudio
from .studios.devtask import DevTaskStudio
from .studios.pdf.toolbars import STAMP_NAMES as STAMP_NAMES_RU
from . import pdfengine

OPEN_FILTER = (_t("Все поддерживаемые (*.pdf *.docx *.doc *.odt *.rtf *.txt *.md *.htm *.html *.csv *.log *.ini "
               "*.json *.xml *.xps *.epub *.fb2 *.fbz *.zip *.mobi *.azw *.azw3 *.cbz *.tex *.bib "
               "*.png *.jpg *.jpeg *.tif *.tiff *.bmp);;"
               "PDF (*.pdf);;"
               "Документы Word и Office (*.docx *.doc *.odt *.rtf);;"
               "Электронные книги (*.epub *.fb2 *.fbz *.fb2.zip *.mobi *.azw *.azw3 *.prc *.cbz);;"
               "LaTeX (*.tex *.bib *.sty *.cls *.ltx);;"
               "Текстовые файлы (") + " ".join("*" + e for e in sorted(officeio.PLAIN_EXTS)) + _t(");;"
               "Веб-страницы (*.htm *.html);;"
               "Изображения, XPS, EPUB (*.png *.jpg *.jpeg *.tif *.tiff *.bmp *.xps *.epub);;"
               "Все файлы (*.*)"))
ZOOM_PRESETS = [25, 50, 75, 100, 125, 150, 200, 300, 400, 800]


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        register_builtin(HANDLERS)  # встроенные студии (идемпотентно)
        self.core = init_core_services()  # службы ядра 2M: аудит, хранилище, рабочие области, процессы
        COMMANDS.services["main_window"] = self  # обработчики команд работают с текущим окном
        register_contexts(lambda: COMMANDS.services.get("main_window"))
        self.setWindowTitle(APP_NAME)
        self.resize(1300, 860)
        self.setAcceptDrops(True)
        self.tts = None
        self.pdf = PdfStudio(self)  # студия PDF: операции над PDF (DKP-DEV-001.07)
        self.code = CodeStudio(self)  # Code Studio: редактор кода и папка проекта (Phase 2)
        self.context_bars = ContextualToolbars()  # панели, объявленные студиями (DKP-DEV-001.08)
        self._fullscreen_state = None

        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.welcome = self._build_welcome()
        self.stack.addWidget(self.welcome)
        self.stack.addWidget(self.tabs)

        self._build_actions()
        self.workspace = Workspace(self)  # док-панели и сеанс (DKP-DEV-001.12)
        self.terminal = TerminalStudio(self)  # встроенный терминал: панель до восстановления раскладки
        self.agents = AgentStudio(self)  # ИИ-агенты: панель «Агент» (Claude Code), агенты в терминале
        self.git = GitStudio(self)  # встроенный Git: панель, коммиты, ветки, история
        self.code.init_panels()  # панель «Проблемы» (языковые серверы) — рядом с терминалом
        self.debug = DebugStudio(self)  # отладчик (DAP): точки останова, шаги, панель «Отладка»
        self.devtask = DevTaskStudio(self)  # задача разработки в отдельной рабочей копии (2J)
        self.devspace = DevWorkspace(self)  # рабочая среда: открытие папки проекта (S-28 §2)
        self._build_menus()
        self._build_toolbars()
        self.status = self.statusBar()
        self.autosave_label = QLabel()
        self.autosave_label.setToolTip(_t("Автосохранение и история изменений (Файл → История изменений…)"))
        self.status.addPermanentWidget(self.autosave_label)
        self.autosaver = AutoSaveController(self)  # автосохранение по сроку и черновики (S-15)
        self.diskwatch = DiskWatcher(self)  # внешние изменения открытых файлов (агенты, другие программы)
        self.status.addPermanentWidget(self.autosaver.label)
        self.status_page = QLabel()
        self.status.addPermanentWidget(self.status_page)
        self.apply_autosave_settings()
        self.update_actions()
        geo = settings().value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        self.workspace.startup()
        self.autosaver.start()
        self.diskwatch.start()
        QTimer.singleShot(0, self.autosaver.restore_orphans)  # черновики после аварийного завершения
        if getattr(self.core, "restore", None):
            from .shell import backup_ui
            QTimer.singleShot(0, lambda: backup_ui.report_restore(self))   # итог восстановления данных из копии

    # ================================================================ UI
    def _build_welcome(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setAlignment(Qt.AlignCenter)
        title = QLabel(_t(f"<h1 style='color:{theme.color('welcome_title')}'>{APP_NAME}</h1>"
                       f"<p style='color:{theme.color('welcome_sub')}'>Просмотр, комментирование и подпись PDF · "
                       "редактирование документов Word, ODT, RTF, LaTeX и текста · чтение электронных книг</p>"))
        title.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)
        row = QHBoxLayout()
        row.setAlignment(Qt.AlignCenter)
        b = QPushButton(_t("  Открыть файл…  "))
        b.setMinimumHeight(40)
        b.clicked.connect(self.open_dialog)
        b2 = QPushButton(_t("  Объединить файлы…  "))
        b2.setMinimumHeight(40)
        b2.clicked.connect(self.pdf.merge_files)
        b3 = QPushButton(_t("  PDF из изображений…  "))
        b3.setMinimumHeight(40)
        b3.clicked.connect(self.pdf.pdf_from_images)
        b4 = QPushButton(_t("  Новый документ  "))
        b4.setMinimumHeight(40)
        b4.clicked.connect(lambda: self.new_text_doc(True))
        row.addWidget(b)
        row.addWidget(b4)
        b5 = QPushButton(_t("  Новый LaTeX  "))
        b5.setMinimumHeight(40)
        b5.clicked.connect(self.new_latex_doc)
        row.addWidget(b5)
        row.addWidget(b2)
        row.addWidget(b3)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        row2.setAlignment(Qt.AlignCenter)
        for text, slot in ((_t("  Новый файл кода  "), lambda: self.code.new_file()),
                           (_t("  Открыть папку проекта…  "), lambda: self.code.open_folder())):
            bc = QPushButton(text)
            bc.setMinimumHeight(40)
            bc.clicked.connect(slot)
            row2.addWidget(bc)
        lay.addLayout(row2)
        lay.addWidget(QLabel(_t("<br><b>Недавние файлы</b> (двойной щелчок — открыть). "
                             "Можно также перетащить файлы (PDF, Word, книги, LaTeX, текст) в это окно.")))
        self.recent_list = QListWidget()
        self.recent_list.setMaximumWidth(760)
        self.recent_list.setMinimumWidth(560)
        self.recent_list.itemDoubleClicked.connect(lambda it: self.open_path(it.text()))
        lay.addWidget(self.recent_list, alignment=Qt.AlignCenter)
        self._fill_recent_list()
        return w

    def _act(self, text, slot=None, shortcut=None, checkable=False, tip=None, icon=None, cmd=None, run=None,
             context=(), perms=()):
        """QAction; при ``cmd`` действие выполняется через реестр команд (ADR-0003, DKP-DEV-001.06).
        ``run(main_window, params)`` — обработчик; по умолчанию вызывается метод окна с именем слота."""
        a = QAction(text, self)
        if shortcut:
            a.setShortcuts([QKeySequence(s) for s in shortcut] if isinstance(shortcut, list)
                           else [QKeySequence(shortcut)])
        a.setCheckable(checkable)
        if cmd:
            if run is None:
                name = slot.__name__
                run = ((lambda mw, p, n=name: getattr(mw, n)(p["on"])) if checkable
                       else (lambda mw, p, n=name: getattr(mw, n)()))
            ensure_command(cmd, text, run, checkable=checkable, context=context, permissions=perms,
                           shortcut=(shortcut[0] if isinstance(shortcut, list) else shortcut or ""),
                           description=tip or "")
            bind(a, cmd, on_error=lambda e: self.statusBar().showMessage(_t(f"Ошибка: {e.message}"), 8000))
        elif slot:
            a.triggered.connect(slot)
        if tip:
            a.setToolTip(tip)
        if icon is not None:
            a.setIcon(self.style().standardIcon(icon) if isinstance(icon, QStyle.StandardPixmap) else icon)
        return a

    def _build_actions(self):
        S = QStyle
        A = self._act
        P, D, AN, PG = ("tab.pdf",), ("tab.document",), ("tab.any",), ("tab.paged",)
        self.act_open = A(_t("Открыть…"), self.open_dialog, "Ctrl+O", icon=S.SP_DialogOpenButton,
                          cmd="file.open", perms={"ui", "read"})
        self.act_save = A(_t("Сохранить"), self.save, "Ctrl+S", icon=S.SP_DialogSaveButton,
                          cmd="file.save", context=AN, perms={"write"})
        self.act_save_as = A(_t("Сохранить как…"), self.save_as, "Ctrl+Shift+S",
                             cmd="file.save_as", context=AN, perms={"ui", "write"})
        self.act_protect = A(_t("Защитить паролем (сохранить копию)…"), self.pdf.save_protected,
                             cmd="pdf.save_protected_copy", context=P, perms={"ui", "write"})
        self.act_print = A(_t("Печать…"), self.print_doc, "Ctrl+P", cmd="file.print", context=AN, perms={"ui"})
        self.act_props = A(_t("Свойства документа…"), self.pdf.properties, "Ctrl+D",
                           cmd="pdf.properties", context=P, perms={"ui"})
        self.act_close = A(_t("Закрыть вкладку"), None, "Ctrl+W", cmd="file.close_tab", context=AN,
                           run=lambda mw, p: mw.close_tab(mw.tabs.currentIndex()))
        self.act_undo = A(_t("Отменить"), self.undo, "Ctrl+Z", icon=S.SP_ArrowBack,
                          cmd="edit.undo", context=AN, perms={"write"})
        self.act_redo = A(_t("Повторить"), self.redo, ["Ctrl+Y", "Ctrl+Shift+Z"], icon=S.SP_ArrowForward,
                          cmd="edit.redo", context=AN, perms={"write"})
        self.act_copy = A(_t("Копировать текст"), self.copy, "Ctrl+C", cmd="edit.copy", context=AN, perms={"read"})
        self.act_select_all = A(_t("Выделить всё"), self.select_all, "Ctrl+A", cmd="edit.select_all", context=AN)
        self.act_find = A(_t("Найти…"), self.focus_search, "Ctrl+F", cmd="edit.find")
        self.act_replace = A(_t("Найти и заменить…"), None, "Ctrl+H", cmd="edit.replace", context=("tab.replace",),
                             perms={"ui"}, run=lambda mw, p: mw.ctab.show_replace())
        self.act_new_latex = A(_t("Новый документ LaTeX…"), self.new_latex_doc,
                               cmd="file.new_latex", perms={"ui", "write"})
        self.act_edit_book = A(_t("Открыть книгу для редактирования…"), self.edit_book_dialog,
                               cmd="file.edit_book", perms={"ui", "read"})
        self.act_new_doc = A(_t("Новый документ (Word)"), None, "Ctrl+N", cmd="file.new_document",
                             run=lambda mw, p: mw.new_text_doc(True))
        self.act_new_txt = A(_t("Новый текстовый файл"), None, "Ctrl+Shift+T", cmd="file.new_text",
                             run=lambda mw, p: mw.new_text_doc(False))
        self.act_export_pdf = A(_t("Сохранить как PDF…"), self.text_to_pdf, cmd="file.export_pdf", context=D,
                                perms={"ui", "write"})
        self.act_page_setup = A(_t("Параметры страницы…"), None, cmd="file.page_setup", context=PG, perms={"ui"},
                                run=lambda mw, p: mw.ctab.page_setup(),
                                tip=_t("Размер бумаги, ориентация и поля документа"))
        self.act_ruler = A(_t("Линейка"), self.toggle_ruler, checkable=True, cmd="view.ruler",
                           tip=_t("Линейка над документом: поля страницы и отступы абзаца"))
        self.act_ruler.setChecked(settings().value("ui/ruler", True, type=bool))
        self.act_find_next = A(_t("Найти далее"), None, "F3", cmd="edit.find_next",
                               run=lambda mw, p: mw.search_step(True))
        self.act_find_prev = A(_t("Найти ранее"), None, "Shift+F3", cmd="edit.find_previous",
                               run=lambda mw, p: mw.search_step(False))

        self.act_zoom_in = A(_t("Увеличить"), None, ["Ctrl++", "Ctrl+="], cmd="view.zoom_in", context=AN,
                             run=lambda mw, p: mw.zoom_step(1))
        self.act_zoom_out = A(_t("Уменьшить"), None, "Ctrl+-", cmd="view.zoom_out", context=AN,
                              run=lambda mw, p: mw.zoom_step(-1))
        self.act_zoom_100 = A(_t("Фактический размер"), None, "Ctrl+0", cmd="view.zoom_reset", context=AN,
                              run=lambda mw, p: mw.zoom_step(0))
        self.act_fit_page = A(_t("Страница целиком"), None, "Ctrl+1", cmd="view.fit_page", context=P,
                              run=lambda mw, p: mw.cur.fit_page())
        self.act_fit_width = A(_t("По ширине"), self.fit_width, "Ctrl+2", cmd="view.fit_width", context=AN)
        self.act_full_width = A(_t("Документ во всю ширину окна"), self.toggle_full_width, "Ctrl+3", checkable=True,
                                cmd="view.full_width",
                                tip=_t("Режим чтения: текст документа занимает всю ширину окна"))
        self.act_full_width.setChecked(settings().value("text/full_width", False, type=bool))
        self.act_two_pages = A(_t("Разворот (две страницы)"), self.toggle_two_pages, checkable=True,
                               cmd="view.two_pages")
        self.act_sidebar = A(_t("Боковая панель"), self.toggle_sidebar, "F4", checkable=True, cmd="view.sidebar")
        self.act_sidebar.setChecked(True)
        self.act_night = A(_t("Ночной режим страниц"), self.toggle_night, checkable=True, cmd="view.night")
        self.act_fields = A(_t("Подсветка полей форм"), self.toggle_fields, checkable=True, cmd="view.form_fields")
        self.act_fields.setChecked(True)
        self.act_fullscreen = A(_t("Полноэкранный режим"), self.toggle_fullscreen, ["F11", "Ctrl+L"], checkable=True,
                                cmd="view.fullscreen")
        self.act_first = A(_t("Первая страница"), None, "Home", cmd="view.first_page", context=P,
                           run=lambda mw, p: mw.cur.go_to_page(0))
        self.act_last = A(_t("Последняя страница"), None, "End", cmd="view.last_page", context=P,
                          run=lambda mw, p: mw.cur.go_to_page(len(mw.cur.doc) - 1))
        self.act_prev = A(_t("Предыдущая страница"), self.prev_page, ["Left", "PgUp"], icon=S.SP_ArrowUp,
                          cmd="view.previous_page", context=P)
        self.act_next = A(_t("Следующая страница"), self.next_page, ["Right", "PgDown"], icon=S.SP_ArrowDown,
                          cmd="view.next_page", context=P)
        self.act_goto = A(_t("Перейти к странице…"), self.goto_dialog, "Ctrl+Shift+N", cmd="view.goto_page",
                          context=P, perms={"ui"})
        self.act_read = A(_t("Читать страницу вслух"), self.read_aloud, "Ctrl+Shift+Y", cmd="view.read_aloud",
                          context=AN)
        self.act_read_stop = A(_t("Остановить чтение"), self.stop_reading, cmd="view.stop_reading")

        # инструменты
        self.tool_group = QActionGroup(self)
        self.tool_actions = {}
        for tool, text, key in (
                (Tool.HAND, _t("✋ Рука"), "H"), (Tool.SELECT, _t("𝐈 Выделение текста"), "V"),
                (Tool.HIGHLIGHT, _t("🖍 Маркер"), None), (Tool.UNDERLINE, _t("U̲ Подчеркнуть"), None),
                (Tool.STRIKE, _t("S̶ Зачеркнуть"), None), (Tool.NOTE, _t("🗨 Заметка"), None),
                (Tool.FREETEXT, _t("🗒 Текстовое поле"), None), (Tool.INK, _t("✏ Карандаш"), None),
                (Tool.RECT, _t("▭ Прямоугольник"), None), (Tool.ELLIPSE, _t("◯ Эллипс"), None),
                (Tool.LINE, _t("╱ Линия"), None), (Tool.ARROW, _t("➚ Стрелка"), None),
                (Tool.STAMP, _t("🔖 Штамп"), None), (Tool.ERASER, _t("🧽 Ластик (удалить)"), None),
                (Tool.TEXT, _t("Aa Добавить текст"), None), (Tool.CHECK, _t("✔ Галочка"), None),
                (Tool.CROSS, _t("✖ Крестик"), None), (Tool.DOT, _t("● Точка"), None),
                (Tool.DATE, _t("📅 Дата"), None), (Tool.SIGNATURE, _t("✍ Подпись"), None),
                (Tool.DIGSIG, _t("🔏 Цифровая подпись (область)"), None)):
            a = QAction(text, self)
            a.setCheckable(True)
            if key:
                a.setShortcut(QKeySequence(key))
            a.triggered.connect(lambda _=False, t=tool: self.set_tool(t))
            self.tool_group.addAction(a)
            self.tool_actions[tool] = a
        self.tool_actions[Tool.HAND].setChecked(True)

    def _build_menus(self):
        mb = self.menuBar()
        m = mb.addMenu(_t("&Файл"))
        m.addAction(self.act_new_doc)
        m.addAction(self.act_new_txt)
        m.addAction(self.act_new_latex)
        m.addAction(self.act_open)
        m.addAction(self.act_edit_book)
        self.act_edit_pdf = self._act(_t("Редактировать текст PDF…"), self.pdf.pdf_to_editor, cmd="pdf.to_editor",
                                      context=("tab.pdf",))
        m.addAction(self.act_edit_pdf)
        self.act_edit_pdf.setToolTip(_t("Перенести текст, шрифты и рисунки PDF в редактор документов"))
        m.addSeparator()
        self.act_project = self._act(_t("Папка проекта…"), self.choose_project_dir, cmd="file.project_folder",
                                     perms={"ui"})
        m.addAction(self.act_project)
        self.act_history = self._act(_t("История изменений…"), self.show_history, "Ctrl+Alt+Z",
                                     cmd="file.history", perms={"ui"})
        m.addAction(self.act_history)
        self.recent_menu = m.addMenu(_t("Недавние файлы"))
        self._fill_recent_menu()
        m.addAction(self._act(_t("Объединить файлы в один PDF…"), self.pdf.merge_files, cmd="pdf.merge_files",
                              perms={"ui", "read"}))
        m.addAction(self._act(_t("Создать PDF из изображений…"), self.pdf.pdf_from_images, cmd="pdf.from_images",
                              perms={"ui", "read"}))
        m.addSeparator()
        m.addAction(self.act_save)
        m.addAction(self.act_save_as)
        m.addAction(self.act_protect)
        self.act_optimize = self._act(_t("Сохранить уменьшенный размер…"), self.pdf.save_optimized,
                                      cmd="pdf.save_optimized_copy", context=("tab.pdf",), perms={"ui", "write"})
        m.addAction(self.act_optimize)
        ex = m.addMenu(_t("Экспорт PDF"))
        self.export_menu = ex
        for text, slot, cid in ((_t("Страницы в изображения (PNG/JPG)…"), self.pdf.export_images, "pdf.export_images"),
                                (_t("Текст (TXT)…"), self.pdf.export_text, "pdf.export_text"),
                                (_t("Документ Word (DOCX)…"), self.pdf.export_docx, "pdf.export_docx")):
            ex.addAction(self._act(text, slot, cmd=cid, context=("tab.pdf",), perms={"ui", "write"}))
        m.addAction(self.act_export_pdf)
        ex.addAction(self._act(_t("Документ как изображения в PDF (растровая копия)…"), self.pdf.export_rasterized,
                               cmd="pdf.export_rasterized", context=("tab.pdf",), perms={"ui", "write"}))
        m.addSeparator()
        m.addAction(self.act_page_setup)
        m.addAction(self.act_print)
        m.addAction(self.act_props)
        m.addSeparator()
        m.addAction(self.act_close)
        m.addAction(self._act(_t("Выход"), None, "Ctrl+Q", cmd="app.quit", run=lambda mw, p: mw.close()))

        m = mb.addMenu(_t("&Правка"))
        m.addAction(self.act_undo)
        m.addAction(self.act_redo)
        m.addSeparator()
        m.addAction(self.act_copy)
        m.addAction(self.act_select_all)
        m.addSeparator()
        m.addAction(self.act_find)
        m.addAction(self.act_find_next)
        m.addAction(self.act_find_prev)
        m.addAction(self.act_replace)
        m.addSeparator()
        m.addAction(self._act(_t("Настройки…"), None, "Ctrl+,", cmd="app.settings", perms={"ui"},
                              run=lambda mw, p: mw.open_settings()))

        m = mb.addMenu(_t("&Вид"))
        self.act_palette = self._act(_t("Палитра команд…"), None, "Ctrl+Shift+P", cmd="app.command_palette",
                                     perms={"ui"}, run=lambda mw, p: mw.show_command_palette())
        m.addAction(self.act_palette)
        m.addSeparator()
        for a in (self.act_zoom_in, self.act_zoom_out, self.act_zoom_100, self.act_fit_page,
                  self.act_fit_width, self.act_full_width):
            m.addAction(a)
        m.addSeparator()
        nav = m.addMenu(_t("Навигация"))
        for a in (self.act_first, self.act_prev, self.act_next, self.act_last, self.act_goto):
            nav.addAction(a)
        m.addAction(self.act_two_pages)
        m.addSeparator()
        m.addAction(self.act_ruler)
        m.addAction(self.act_sidebar)
        m.addAction(self.act_night)
        m.addAction(self.act_fields)
        m.addAction(self.act_fullscreen)
        m.addSeparator()
        m.addAction(self.act_read)
        m.addAction(self.act_read_stop)
        m.addSeparator()
        panels = m.addMenu(_t("Панели и сеанс"))
        for a in self.workspace.menu_actions():
            panels.addAction(a)
        panels.addSeparator()
        panels.addAction(self.devspace.make_action())

        self.view_pdf_actions = [self.act_sidebar, self.act_fields]
        m = mb.addMenu(_t("&Комментарии"))
        self.pdf_menus = [m]
        for t in (Tool.HAND, Tool.SELECT, None, Tool.HIGHLIGHT, Tool.UNDERLINE, Tool.STRIKE, None,
                  Tool.NOTE, Tool.FREETEXT, Tool.INK, Tool.RECT, Tool.ELLIPSE, Tool.LINE,
                  Tool.ARROW, None, Tool.ERASER):
            if t is None:
                m.addSeparator()
            else:
                m.addAction(self.tool_actions[t])
        sm = m.addMenu(_t("🔖 Штамп"))
        for k, name in enumerate(STAMP_NAMES_RU):
            sm.addAction(name, lambda k=k: self.use_stamp(k))
        m.addSeparator()
        m.addAction(self._act(_t("Сделать комментарии постоянными (сгладить)…"), self.pdf.flatten,
                              cmd="pdf.annotations.flatten", context=("tab.pdf",), perms={"write"}))
        m.addAction(self._act(_t("Удалить все комментарии…"), self.pdf.delete_all_annots,
                              cmd="pdf.annotations.delete_all", context=("tab.pdf",), perms={"write"}))

        m = mb.addMenu(_t("&Заполнить и подписать"))
        self.pdf_menus.append(m)
        for t in (Tool.TEXT, Tool.CHECK, Tool.CROSS, Tool.DOT, Tool.DATE):
            m.addAction(self.tool_actions[t])
        m.addSeparator()
        self.sign_menu = m.addMenu(_t("✍ Подписать собственноручно"))
        self.sign_menu.aboutToShow.connect(self._fill_sign_menu)
        m.addAction(self._act(_t("Управление сохранёнными подписями…"), self.manage_signatures,
                              cmd="sign.manage_signatures", perms={"ui"}))
        m.addSeparator()
        m.addAction(self.tool_actions[Tool.DIGSIG])
        m.addAction(self._act(_t("🔏 Невидимая цифровая подпись…"), self.pdf.sign_invisible,
                              cmd="sign.invisible_signature", context=("tab.pdf",), perms={"ui", "write"}))
        m.addAction(self._act(_t("🛡 Проверить подписи…"), self.pdf.verify_signatures,
                              cmd="sign.verify", context=("tab.pdf",), perms={"ui", "read"}))
        m.addSeparator()
        m.addAction(self._act(_t("Создать цифровое удостоверение (сертификат)…"), self.create_certificate,
                              cmd="sign.create_certificate", perms={"ui", "write"}))
        m.addAction(self._act(_t("Доверенные сертификаты…"), self.manage_trust, cmd="sign.trusted_certificates",
                              perms={"ui"}))

        m = mb.addMenu(_t("&Страницы"))
        self.pdf_menus.append(m)
        A, W = self._act, {"write"}
        m.addAction(A(_t("Повернуть по часовой"), None, "Ctrl+Shift+=", cmd="pdf.pages.rotate_cw", context=("tab.pdf",),
                      perms=W, run=lambda mw, p: mw.pdf.pages_op("rot", 90)))
        m.addAction(A(_t("Повернуть против часовой"), None, "Ctrl+Shift+-", cmd="pdf.pages.rotate_ccw", context=("tab.pdf",),
                      perms=W, run=lambda mw, p: mw.pdf.pages_op("rot", -90)))
        m.addAction(A(_t("Повернуть все страницы…"), self.pdf.rotate_all, cmd="pdf.pages.rotate_all", context=("tab.pdf",),
                      perms={"ui", "write"}))
        m.addSeparator()
        m.addAction(A(_t("Вставить пустую страницу"), None, cmd="pdf.pages.insert_blank", context=("tab.pdf",), perms=W,
                      run=lambda mw, p: mw.cur.insert_blank(mw.cur.current_page)))
        m.addAction(A(_t("Вставить страницы из файла…"), None, cmd="pdf.pages.insert_from_file", context=("tab.pdf",),
                      perms={"ui", "read", "write"}, run=lambda mw, p: mw.pdf.insert_from_file(mw.cur.current_page)))
        m.addAction(A(_t("Извлечь страницы…"), None, cmd="pdf.pages.extract", context=("tab.pdf",), perms={"ui", "write"},
                      run=lambda mw, p: mw.pdf.extract_pages(None)))
        m.addAction(A(_t("Разделить документ…"), self.pdf.split_document, cmd="pdf.pages.split", context=("tab.pdf",),
                      perms={"ui", "write"}))
        m.addSeparator()
        m.addAction(A(_t("Переместить страницу вверх"), None, cmd="pdf.pages.move_up", context=("tab.pdf",), perms=W,
                      run=lambda mw, p: mw.cur.move_page(mw.cur.current_page, -1)))
        m.addAction(A(_t("Переместить страницу вниз"), None, cmd="pdf.pages.move_down", context=("tab.pdf",), perms=W,
                      run=lambda mw, p: mw.cur.move_page(mw.cur.current_page, 1)))
        m.addSeparator()
        m.addAction(A(_t("Удалить страницы…"), self.pdf.delete_pages_dialog, cmd="pdf.pages.delete", context=("tab.pdf",),
                      perms={"ui", "write"}))

        self.devtask.build_menu(self.code.build_menu(mb))
        self.debug.build_menu(mb)
        self.terminal.build_menu(mb)
        self.agents.build_menu(mb)
        self.git.build_menu(mb)

        self.act_secrets = self._act(_t("Секреты DKP OS…"), None, cmd="secrets.manage", perms={"ui"},
                                     run=lambda mw, p: mw.show_secrets() is not None)
        self.act_trust = self._act(_t("Доверенные издатели…"), None, cmd="signing.trust", perms={"ui"},
                                   run=lambda mw, p: mw.show_trusted_publishers() is not None)
        self.act_sandbox = self._act(_t("Песочницы…"), None, cmd="sandbox.panel", perms={"ui"},
                                     run=lambda mw, p: mw.show_sandbox() is not None)
        self.act_modules = self._act(_t("Подсистемы…"), None, cmd="modules.manage", perms={"ui"},
                                     run=lambda mw, p: mw.show_modules() is not None)
        self.act_deps = self._act(_t("Зависимости…"), None, cmd="deps.manage", perms={"ui"},
                                  run=lambda mw, p: mw.show_deps() is not None)
        # S-25 §14, D-086: резервная копия данных DKP OS и восстановление при следующем запуске
        from .shell import backup_ui
        self.act_backup = self._act(_t("Резервная копия данных…"), None, cmd="data.backup", perms={"ui"},
                                    run=lambda mw, p: backup_ui.backup_data(mw) is not None)
        self.act_restore = self._act(_t("Восстановить данные из копии…"), None, cmd="data.restore", perms={"ui"},
                                     run=lambda mw, p: backup_ui.restore_data(mw) is not None)
        self._init_modules()
        self._init_deps()
        self.tools_menu = mb.addMenu(_t("&Инструменты"))
        self.tools_menu.aboutToShow.connect(self._fill_tools_menu)

        m = mb.addMenu(_t("&Справка"))
        m.setObjectName("menu.help")          # меню подсистем вставляются перед ним (порт ui 1.1)
        m.addAction(self._act(_t("Руководство пользователя"), self.show_manual, "F1", cmd="help.manual"))
        m.addAction(self._act(_t("Горячие клавиши"), None, cmd="help.shortcuts", perms={"ui"},
                              run=lambda mw, p: ShortcutsDialog(mw).exec()))
        m.addAction(self._act(_t("О программе"), self.about, cmd="help.about", perms={"ui"}))

    def _build_toolbars(self):
        tb = QToolBar(_t("Основная"))
        tb.setObjectName("main_tb")
        tb.setIconSize(QSize(20, 20))
        tb.setMovable(False)
        self.addToolBar(tb)
        tb.addAction(self.act_open)
        tb.addAction(self.act_save)
        b = QToolButton()
        b.setText("🖨")
        b.setToolTip(_t("Печать (Ctrl+P)"))
        b.clicked.connect(self.print_doc)
        tb.addWidget(b)
        tb.addSeparator()
        tb.addAction(self.act_undo)
        tb.addAction(self.act_redo)
        tb.addSeparator()
        nav_acts = [tb.addAction(self.act_prev) or self.act_prev]
        self.page_edit = QLineEdit()
        self.page_edit.setFixedWidth(46)
        self.page_edit.setAlignment(Qt.AlignCenter)
        self.page_edit.setValidator(QIntValidator(1, 999999))
        self.page_edit.returnPressed.connect(self._page_entered)
        nav_acts.append(tb.addWidget(self.page_edit))
        self.page_count = QLabel(" / 0 ")
        nav_acts.append(tb.addWidget(self.page_count))
        tb.addAction(self.act_next)
        nav_acts.append(self.act_next)
        tb.addSeparator()
        zo = QToolButton()
        zo.setText("－")
        zo.setToolTip(_t("Уменьшить"))
        zo.clicked.connect(self.act_zoom_out.trigger)
        zoom_acts = [tb.addWidget(zo)]
        self.zoom_combo = QComboBox()
        self.zoom_combo.setEditable(True)
        self.zoom_combo.setFixedWidth(120)
        self.zoom_combo.addItems([f"{z}%" for z in ZOOM_PRESETS] + [_t("По ширине"), _t("Страница целиком")])
        self.zoom_combo.activated.connect(self._zoom_combo)
        self.zoom_combo.lineEdit().returnPressed.connect(lambda: self._zoom_combo(-1))
        zoom_acts.append(tb.addWidget(self.zoom_combo))
        zi = QToolButton()
        zi.setText("＋")
        zi.setToolTip(_t("Увеличить"))
        zi.clicked.connect(self.act_zoom_in.trigger)
        zoom_acts.append(tb.addWidget(zi))
        tb.addSeparator()
        tb.addAction(self.tool_actions[Tool.HAND])
        tb.addAction(self.tool_actions[Tool.SELECT])
        tb.addSeparator()
        sign_btn = QToolButton()
        sign_btn.setText(_t("✍ Подписать"))
        sign_btn.setPopupMode(QToolButton.InstantPopup)
        sign_btn.setMenu(self.sign_menu)
        tb.addWidget(sign_btn)
        dig = QToolButton()
        dig.setText(_t("🔏 Цифровая подпись"))
        dmenu = QMenu(dig)
        dmenu.addAction(_t("Выделить область и подписать"), lambda: self.set_tool(Tool.DIGSIG))
        dmenu.addAction(_t("Невидимая подпись…"), self.pdf.sign_invisible)
        dmenu.addAction(_t("Проверить подписи…"), self.pdf.verify_signatures)
        dmenu.addAction(_t("Создать цифровое удостоверение…"), self.create_certificate)
        dig.setMenu(dmenu)
        dig.setPopupMode(QToolButton.InstantPopup)
        tb.addWidget(dig)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        spacer_act = tb.addWidget(spacer)
        acts = tb.actions()
        # кнопки, нужные только для PDF (страницы, масштаб, инструменты, подписи)
        self.pdf_tb_actions = acts[acts.index(self.act_redo) + 2:acts.index(spacer_act)]
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(_t("🔍 Найти текст…"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedWidth(220)
        self.search_edit.returnPressed.connect(self._search_enter)
        self.search_edit.textChanged.connect(self._search_changed)
        search_acts = [tb.addWidget(self.search_edit)]
        self.search_case = QCheckBox("Aa")
        self.search_case.setToolTip(_t("Учитывать регистр"))
        self.search_whole = QCheckBox(_t("Слово"))
        self.search_whole.setToolTip(_t("Только целые слова"))
        for cb in (self.search_case, self.search_whole):
            cb.toggled.connect(lambda _: self._search_changed(self.search_edit.text()))
            search_acts.append(tb.addWidget(cb))
        for text, fwd in (("▲", False), ("▼", True)):
            b = QToolButton()
            b.setText(text)
            b.clicked.connect(lambda _=False, f=fwd: self.search_step(f))
            search_acts.append(tb.addWidget(b))
        self.search_info = QLabel("")
        self.search_info.setMinimumWidth(70)
        search_acts.append(tb.addWidget(self.search_info))
        for group, acts_ in ((_t("Навигация по страницам"), nav_acts), (_t("Масштаб"), zoom_acts),
                             (_t("Поиск"), search_acts)):
            for a in acts_:
                a.setProperty("tb_group", group)

        # контекстные панели студии PDF (DKP-DEV-001.08): студия строит и объявляет их сама
        studio_bars = self.pdf.contribute_toolbars(self.context_bars, self.pdf_tb_actions)
        self.toolbars = [tb, *studio_bars]
        REGISTRY.open_preferences = lambda: self.open_settings(2)
        REGISTRY.register("pdf.main", tb, self)

    # ================================================================ состояние
    @property
    def cur(self) -> DocumentTab:
        w = self.tabs.currentWidget()
        return w if isinstance(w, DocumentTab) else None

    @property
    def ctab(self):
        """Текущая вкладка не-PDF: документ, LaTeX или книга."""
        w = self.tabs.currentWidget()
        return w if isinstance(w, (TextDocTab, BookTab)) else None

    @property
    def mtab(self):
        """Текущая вкладка документа подсистемы (порт ui 1.1: протокол вкладки, без особых классов)."""
        w = self.tabs.currentWidget()
        return w if getattr(w, "module_tab", False) else None

    def add_module_tab(self, tab):
        """Вкладка документа подсистемы (Graphics Studio и др.) в общей области вкладок."""
        if hasattr(tab, "modifiedChanged"):
            tab.modifiedChanged.connect(lambda *_a, t=tab: self.refresh_tab_title(t))
        if hasattr(tab, "statusChanged"):
            tab.statusChanged.connect(lambda *_a, t=tab: t is self.mtab and self.update_page_info())
        idx = self.tabs.addTab(tab, tab.title)
        self.tabs.setTabToolTip(idx, tab.path or "")
        self.tabs.setCurrentIndex(idx)
        self.stack.setCurrentIndex(1)
        if tab.path:
            self.add_recent(tab.path)
        self.update_actions()
        return tab

    def close_module_tab(self, tab):
        """Закрыть вкладку подсистемы без вопроса (подсистема отключается; изменения — в копии восстановления)."""
        k = self.tabs.indexOf(tab)
        if k < 0:
            return
        self.tabs.removeTab(k)
        try:
            tab.close_document()
        finally:
            tab.deleteLater()
        self._autosave_forget_closed()
        self.update_actions()

    def update_actions(self):
        t = self.cur
        ct = self.ctab
        mt = self.mtab
        has = t is not None
        anyt = has or ct is not None
        for a in (self.act_save, self.act_save_as, self.act_print, self.act_close, self.act_find,
                  self.act_copy, self.act_select_all, self.act_zoom_in, self.act_zoom_out, self.act_zoom_100):
            a.setEnabled(anyt)
        if mt is not None:              # вкладка подсистемы: общие действия — по её методам (протокол вкладки)
            caps = tab_capabilities(mt)
            for a, cap in ((self.act_save, "save"), (self.act_save_as, "save_as"), (self.act_close, None),
                           (self.act_print, "print"), (self.act_copy, "copy"), (self.act_select_all, "select_all"),
                           (self.act_zoom_in, "zoom"), (self.act_zoom_out, "zoom"), (self.act_zoom_100, "zoom"),
                           (self.act_find, "find")):
                a.setEnabled(cap is None or cap in caps)
        for a in (self.act_props, self.act_protect, self.act_fit_page, self.act_two_pages,
                  self.act_night, self.act_first, self.act_last, self.act_prev, self.act_next, self.act_goto,
                  self.act_optimize, self.act_edit_pdf, self.export_menu.menuAction(), *self.view_pdf_actions,
                  *(m.menuAction() for m in self.pdf_menus)):
            a.setEnabled(has)
        self.act_replace.setEnabled("replace" in tab_capabilities(ct))
        self.act_export_pdf.setEnabled(ct is not None)
        paged = getattr(ct, "ruler", None) is not None  # документ с листом (Word, ODT, RTF, HTML, книга)
        self.act_page_setup.setEnabled(paged)
        self.act_ruler.setEnabled(paged)
        self.act_full_width.setEnabled(paged)
        self.act_fit_width.setEnabled(has or (paged and not self.act_full_width.isChecked()))
        self.page_edit.setEnabled(not ct)
        self.zoom_combo.setEnabled(not ct or paged)
        if ct:
            self.act_undo.setEnabled(ct.can_undo())
            self.act_redo.setEnabled(ct.can_redo())
        elif mt is not None:
            self.act_undo.setEnabled(bool(getattr(mt, "can_undo", lambda: False)()))
            self.act_redo.setEnabled(bool(getattr(mt, "can_redo", lambda: False)()))
        else:
            self.act_undo.setEnabled(has and bool(t.undo_stack))
            self.act_redo.setEnabled(has and bool(t.redo_stack))
        self.stack.setCurrentIndex(1 if self.tabs.count() else 0)
        if anyt or mt is not None:
            self.setWindowTitle(f"{(t or ct or mt).title} — {APP_NAME}")
        else:
            self.setWindowTitle(APP_NAME)
            self.page_count.setText(" / 0 ")
            self.page_edit.clear()

    def update_page_info(self):
        ct = self.ctab
        if ct:
            self.page_edit.clear()
            self.page_count.setText(" ")
            self.status_page.setText(ct.status_text())
            if getattr(ct, "ruler", None) is not None and not self.zoom_combo.lineEdit().hasFocus():
                ed = ct.editor
                self.zoom_combo.setEditText(_t("По ширине") if ed.fit_width and not ed.full_width
                                            else f"{ed.zoom * 100:.0f}%")
            return
        t = self.cur
        if not t:
            return
        self.page_edit.setText(str(t.current_page + 1))
        self.page_count.setText(f" / {len(t.doc)} ")
        self.status_page.setText(_t(f"Страница {t.current_page + 1} из {len(t.doc)}   |   "
                                 f"{t.canvas.zoom * 100:.0f}%"))

    def _sync_toolbars(self):
        # контекстные панели студий — по виду активной вкладки (DKP-DEV-001.08)
        info = tab_info(self.tabs.currentWidget())
        self.context_bars.sync(info["kind"] if info else None, bars_allowed=not self.act_fullscreen.isChecked())
        text_mode = self.ctab is not None
        # Ctrl+L в редакторе занято выравниванием по левому краю; F11 на паузе отладки — шаг с заходом
        keys = [] if getattr(getattr(self, "debug", None), "paused", False) else ["F11"]
        if not text_mode:
            keys.append("Ctrl+L")
        self.act_fullscreen.setShortcuts([QKeySequence(k) for k in keys])

    def _tab_changed(self, _):
        self._sync_toolbars()
        if hasattr(self, "debug"):
            self.debug.update_actions()  # F5/F9 отладки — только во вкладке кода
        if hasattr(self, "autosaver"):
            self.autosaver.refresh()  # счётчик показывает состояние текущего документа
        if hasattr(self, "diskwatch") and self.tabs.currentWidget() is not None:
            self.diskwatch.check(self.tabs.currentWidget())  # файл могли изменить, пока вкладка была скрыта
        ct = self.ctab
        if ct:
            self.search_info.setText("")
            self._focus_tab(ct)
        t = self.cur
        if t:
            self.apply_props()
            self.set_tool(t.canvas.tool, from_tab=True)
            self.act_two_pages.setChecked(t.canvas.columns == 2)
            self.act_night.setChecked(t.canvas.night)
            self._zoom_changed(t.canvas.zoom)
            self.search_info.setText("")
        self.update_page_info()
        self.update_actions()
        info = tab_info(self.tabs.currentWidget())
        if info is not None:
            BUS.publish("tab.activated", info, source="shell")

    def _zoom_changed(self, z):
        if self.cur and self.cur.fit_mode == "width":
            self.zoom_combo.setEditText(_t("По ширине"))
        elif self.cur and self.cur.fit_mode == "page":
            self.zoom_combo.setEditText(_t("Страница целиком"))
        else:
            self.zoom_combo.setEditText(f"{z * 100:.0f}%")
        self.update_page_info()

    def _zoom_combo(self, _):
        t = self.cur
        text = self.zoom_combo.currentText().strip()
        ct = self.ctab
        if getattr(ct, "ruler", None) is not None:
            if text.startswith(_t("По ширине")) or text.startswith(_t("Страница")):
                ct.fit_width()
            else:
                try:
                    ct.set_zoom(float(text.rstrip("%").replace(",", ".")) / 100)
                except ValueError:
                    pass
            ct.editor.setFocus()
            return
        if not t:
            return
        if text.startswith(_t("По ширине")):
            t.fit_width()
        elif text.startswith(_t("Страница")):
            t.fit_page()
        else:
            try:
                t.set_zoom(float(text.rstrip("%").replace(",", ".")) / 100)
            except ValueError:
                pass
        t.canvas.setFocus()

    def _page_entered(self):
        if self.cur and self.page_edit.text():
            self.cur.go_to_page(int(self.page_edit.text()) - 1)
            self.cur.canvas.setFocus()

    def prev_page(self):
        t = self.cur
        if t:
            t.go_to_page(t.current_page - t.canvas.columns)

    def next_page(self):
        t = self.cur
        if t:
            t.go_to_page(t.current_page + t.canvas.columns)

    def goto_dialog(self):
        t = self.cur
        if not t:
            return
        n, ok = QInputDialog.getInt(self, _t("Перейти к странице"), _t(f"Номер страницы (1–{len(t.doc)}):"),
                                    t.current_page + 1, 1, len(t.doc))
        if ok:
            t.go_to_page(n - 1)

    # ================================================================ файлы
    def open_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(self, _t("Открыть"), settings().value("last_dir", ""), OPEN_FILTER)
        for p in paths:
            self.open_path(p)

    def open_files(self, paths):
        for p in paths:
            self.open_path(p)

    def open_path(self, path):
        path = os.path.abspath(path)
        for k in range(self.tabs.count()):
            t = self.tabs.widget(k)
            if t.path and os.path.normcase(t.path) == os.path.normcase(path):
                self.tabs.setCurrentIndex(k)
                return t
        if not os.path.exists(path):
            QMessageBox.warning(self, APP_NAME, _t(f"Файл не найден:\n{path}"))
            self._remove_recent(path)
            return None
        # формат распознаётся реестром форматов, вкладку создаёт обработчик студии (DKP-DEV-001.04)
        try:
            return HANDLERS.open(self, path)
        except HandlerFailure as e:  # все обработчики упали — оболочка продолжает работать (DKP-DEV-001.17)
            QMessageBox.critical(self, APP_NAME, _t(f"Не удалось открыть файл:\n{path}\n\n{e}"))
            return None

    def module_required(self, path, module_name):
        """Формат открывает подсистема, а она выключена: объяснить и предложить «Подсистемы DKP OS»."""
        r = QMessageBox.question(self, APP_NAME,
                                 _t(f"Этот файл открывает подсистема «{module_name}», она не включена:\n{path}") +
                                 "\n\n" + _t("Открыть «Подсистемы DKP OS»?"))
        if r == QMessageBox.Yes:
            self.show_modules()
        return None

    def open_text(self, path):
        try:
            tab = TextDocTab.open_file(self, path)
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, _t(f"Не удалось открыть документ:\n{e}"))
            return None
        return self.add_text_tab(tab)

    def open_book(self, path):
        try:
            tab = BookTab(self, path)
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, _t(f"Не удалось открыть книгу:\n{e}"))
            return None
        return self.add_text_tab(tab)

    def edit_book(self, path):
        for k in range(self.tabs.count()):
            t = self.tabs.widget(k)
            if isinstance(t, TextDocTab) and t.path and os.path.normcase(t.path) == os.path.normcase(path):
                self.tabs.setCurrentIndex(k)
                return t
        try:
            tab = TextDocTab.open_book(self, path)
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, _t(f"Не удалось открыть книгу для редактирования:\n{e}"))
            return None
        return self.add_text_tab(tab)

    def edit_book_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, _t("Книга для редактирования"), settings().value("last_dir", ""),
                                              _t("Электронные книги (*.epub *.fb2 *.fbz *.fb2.zip *.mobi *.azw *.azw3)"))
        if path:
            self.edit_book(path)

    def open_latex(self, path):
        try:
            tab = LatexTab.open_file(self, path)
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, _t(f"Не удалось открыть файл LaTeX:\n{e}"))
            return None
        return self.add_text_tab(tab)

    def new_latex_doc(self):
        tab = LatexTab.new_document(self)
        if tab is not None:
            self.add_text_tab(tab)
            QTimer.singleShot(200, tab.compile)

    def new_text_doc(self, rich=True):
        return self.add_text_tab(TextDocTab.new_document(self, rich))

    @staticmethod
    def _focus_tab(tab):
        w = getattr(tab, "editor", None) or getattr(tab, "view", None)
        if w is not None:
            w.setFocus()

    def add_text_tab(self, tab):
        self.init_project(tab)
        tab.modifiedChanged.connect(lambda _, t=tab: self.refresh_tab_title(t))
        tab.statusChanged.connect(lambda t=tab: t is self.ctab and self.update_page_info())
        idx = self.tabs.addTab(tab, tab.title)
        self.tabs.setTabToolTip(idx, tab.path or "")
        self.tabs.setCurrentIndex(idx)
        self.stack.setCurrentIndex(1)
        if tab.path:
            self.add_recent(tab.path)
            settings().setValue("last_dir", os.path.dirname(tab.path))
        self._focus_tab(tab)
        self.update_page_info()
        self.update_actions()
        return tab

    def refresh_tab_title(self, tab):
        k = self.tabs.indexOf(tab)
        if k >= 0:
            self.tabs.setTabText(k, tab.title)
            self.tabs.setTabToolTip(k, tab.path or "")
        self.update_actions()
        if hasattr(self, "autosaver"):
            self.autosaver.refresh(tab)  # первая правка запускает срок; сохранение сразу скрывает счётчик

    def _remember_page(self, tab):
        if tab.path:
            settings().setValue("last_page/" + tab.path.lower(), tab.current_page)

    def close_tab(self, idx):
        tab = self.tabs.widget(idx)
        if tab is None:
            return True
        if tab.modified:
            self.tabs.setCurrentIndex(idx)
            r = QMessageBox.question(self, APP_NAME, _t(f"Сохранить изменения в «{tab.title.lstrip('*')}»?"),
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return False
            if r == QMessageBox.Save and not self.save():
                return False
            if r == QMessageBox.Discard and callable(getattr(tab, "discard_changes", None)):
                tab.discard_changes()       # отказ от изменений: копия восстановления не нужна
        self.tabs.removeTab(idx)
        if isinstance(tab, (TextDocTab, BookTab)):
            tab.close_document()
        else:
            self._remember_page(tab)
            tab.close_document()
        tab.deleteLater()
        self._autosave_forget_closed()
        self.update_actions()
        return True

    def _autosave_forget_closed(self):
        """Автосохранение сразу отпускает закрытую вкладку (иначе — на следующем тике): память большого
        документа (изображение Graphics Studio) освобождается при закрытии (S-30 C7)."""
        if hasattr(self, "autosaver"):
            self.autosaver.sync()

    def closeEvent(self, e):
        if not self.agents.confirm_quit() or not self.terminal.confirm_quit():  # агент или программа работает
            e.ignore()
            return
        self.workspace.save()  # вкладки сеанса и раскладка панелей — до закрытия вкладок
        self.devspace.save_layout(self.code.project_root)  # раскладка открытого проекта
        while self.tabs.count():
            if not self.close_tab(self.tabs.count() - 1):
                e.ignore()
                return
        settings().setValue("geometry", self.saveGeometry())
        self.autosaver.shutdown()  # нормальный выход: черновики восстановления больше не нужны
        self.diskwatch.stop()
        self.agents.shutdown()
        self.terminal.shutdown()
        TASKS.cancel_where(lambda st: True)  # фоновые задачи окна (с их процессами)
        self.code.shutdown()  # языковые серверы
        try:
            self.modules.deactivate_all()  # подсистемы снимают команды, подписки, задачи
        except Exception:
            pass
        self.debug.shutdown()  # отлаживаемая программа и адаптер
        e.accept()

    def save(self):
        if self.mtab is not None:
            return self._module_saved(self.mtab, self.mtab.save())
        if self.ctab:
            return self._text_saved(self.ctab, self.ctab.save())
        return self.pdf.save_tab(self.cur)

    def save_as(self):
        if self.mtab is not None:
            return self._module_saved(self.mtab, self.mtab.save_as())
        if self.ctab:
            return self._text_saved(self.ctab, self.ctab.save_as())
        return self.pdf.save_tab_as(self.cur)

    def _module_saved(self, tab, ok):
        if ok:
            self.refresh_tab_title(tab)
            if tab.path:
                self.add_recent(tab.path)
            self.status.showMessage(_t(f"Сохранено: {tab.path}"), 5000)
        return bool(ok)

    def _text_saved(self, tab, ok):
        if ok:
            if not getattr(tab, "history_dir", None):
                self.init_project(tab)
            self.record_history(tab, "save")
            self.refresh_tab_title(tab)
            self.add_recent(tab.path)
            self.status.showMessage(_t(f"Сохранено: {tab.path}"), 5000)
            self.update_page_info()
        return ok

    # ---------------------------------------------------------------- недавние
    def _recent(self):
        return [p for p in settings().value("recent", [], type=list) if p]

    def add_recent(self, path):
        r = [p for p in self._recent() if os.path.normcase(p) != os.path.normcase(path)]
        r.insert(0, path)
        settings().setValue("recent", r[:15])
        self._fill_recent_menu()
        self._fill_recent_list()

    def _remove_recent(self, path):
        settings().setValue("recent", [p for p in self._recent() if p != path])
        self._fill_recent_menu()
        self._fill_recent_list()

    def _fill_recent_menu(self):
        if not hasattr(self, "recent_menu"):
            return
        self.recent_menu.clear()
        for p in self._recent():
            self.recent_menu.addAction(p, lambda p=p: self.open_path(p))
        if not self._recent():
            self.recent_menu.addAction(_t("(пусто)")).setEnabled(False)
        else:
            self.recent_menu.addSeparator()
            self.recent_menu.addAction(_t("Очистить список"), lambda: (settings().setValue("recent", []),
                                                                   self._fill_recent_menu(),
                                                                   self._fill_recent_list()))

    def _fill_recent_list(self):
        if hasattr(self, "recent_list"):
            self.recent_list.clear()
            self.recent_list.addItems(self._recent())

    # ---------------------------------------------------------------- drag&drop
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile():
                self.open_path(u.toLocalFile())

    # ================================================================ вид
    def toggle_two_pages(self, on):
        t = self.cur
        if t:
            t.canvas.columns = 2 if on else 1
            t._on_resize()
            t.go_to_page(t.current_page)

    def _pdf_tabs(self):
        return [w for w in (self.tabs.widget(k) for k in range(self.tabs.count())) if isinstance(w, DocumentTab)]

    def toggle_sidebar(self, on):
        for t in self._pdf_tabs():
            t.sidebar.setVisible(on)

    def _paged_tabs(self):
        """Вкладки документов с листом (Word, ODT, RTF, HTML, книги в редакторе)."""
        return [t for t in (self.tabs.widget(k) for k in range(self.tabs.count()))
                if isinstance(t, TextDocTab) and t.ruler is not None]

    def toggle_ruler(self, on):
        settings().setValue("ui/ruler", bool(on))
        for t in self._paged_tabs():
            t.set_ruler_visible(on)

    def fit_width(self):
        if self.cur:
            self.cur.fit_width()
        elif getattr(self.ctab, "ruler", None) is not None:
            self.ctab.fit_width()

    def toggle_full_width(self, on):
        settings().setValue("text/full_width", bool(on))
        for t in self._paged_tabs():
            t.set_full_width(on)
        self.update_actions()
        self.update_page_info()

    def toggle_night(self, on):
        t = self.cur
        if t:
            t.canvas.night = on
            t.canvas.invalidate()

    def toggle_fields(self, on):
        for t in self._pdf_tabs():
            c = t.canvas
            c.show_fields = on
            c.update()

    def toggle_fullscreen(self, on):
        if on:
            self._fullscreen_state = (self.isMaximized(), self.act_sidebar.isChecked())
            for tb in self.toolbars:
                tb.hide()
            self.menuBar().hide()
            self.status.hide()
            self.tabs.tabBar().hide()
            self.toggle_sidebar(False)
            for t in self._paged_tabs():
                t.set_reading_view(True)
            self.showFullScreen()
            if self.cur:
                QTimer.singleShot(100, self.cur.fit_page)
            self.status.showMessage(_t("Esc или F11 — выход из полноэкранного режима"))
        else:
            for tb in self.toolbars:
                if tb not in self.context_bars.toolbars():  # контекстные — по виду вкладки (_sync_toolbars)
                    tb.show()
            self.menuBar().show()
            self.status.show()
            self.tabs.tabBar().show()
            for t in self._paged_tabs():
                t.set_reading_view(False)
            maxed, side = self._fullscreen_state or (False, True)
            self.toggle_sidebar(side)
            self.showMaximized() if maxed else self.showNormal()
            self._sync_toolbars()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape and self.act_fullscreen.isChecked():
            self.act_fullscreen.setChecked(False)
            self.toggle_fullscreen(False)
        else:
            super().keyPressEvent(e)

    # ================================================================ поиск
    def focus_search(self):
        if self.ctab:
            sel = self.ctab.selected_text()
            if sel and "\n" not in sel and len(sel) < 80:
                self.search_edit.setText(sel)
        if self.cur:
            sel = self.cur.canvas.selected_text()
            if sel and "\n" not in sel and len(sel) < 80:
                self.search_edit.setText(sel)
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def _search_changed(self, text):
        if self.ctab:
            self.ctab.clear_search()
            self.ctab.search_term = None
        if self.cur:
            self.cur.clear_search()
            self.cur.search_term = None
        self.search_info.setText("")

    def _search_enter(self):
        self.search_step(True)

    def search_step(self, forward=True):
        text = self.search_edit.text().strip()
        if self.ctab and text:
            r = self.ctab.find(text, self.search_case.isChecked(), self.search_whole.isChecked(), forward)
            self.search_info.setText(_t(f" {r[0]} из {r[1]}") if r else _t(" не найдено"))
            return
        t = self.cur
        if not t or not text:
            return
        if t.search_term != text:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                n = t.search(text, self.search_case.isChecked(), self.search_whole.isChecked())
            finally:
                QApplication.restoreOverrideCursor()
            if not n:
                self.search_info.setText(_t(" не найдено"))
                return
        r = t.search_step(forward)
        if r:
            self.search_info.setText(_t(f" {r[0]} из {r[1]}"))

    # ================================================================ инструменты
    def set_tool(self, tool, from_tab=False):
        t = self.cur
        if tool == Tool.SIGNATURE and t and not t.canvas.sig_png:
            if not self.choose_signature():
                tool = Tool.HAND
        a = self.tool_actions.get(tool)
        if a:
            a.setChecked(True)
        if t:
            t.canvas.tool = tool
            if tool not in (Tool.SELECT,) and not from_tab:
                t.canvas.clear_selection()
            t.canvas.setCursor(Qt.ArrowCursor)
            t.canvas.update()
            hints = {
                Tool.DIGSIG: _t("Выделите мышью область для цифровой подписи (или щёлкните)."),
                Tool.SIGNATURE: _t("Щёлкните, чтобы поставить подпись, или растяните рамку нужного размера."),
                Tool.HIGHLIGHT: _t("Выделите текст для маркировки."),
                Tool.TEXT: _t("Щёлкните место, куда добавить текст."),
                Tool.ERASER: _t("Щёлкните по комментарию, чтобы удалить его."),
                Tool.HAND: _t("Щелчок по комментарию — выбрать (перетащить — переместить, двойной щелчок — свойства, Del — удалить)."),
            }
            if tool in hints:
                self.status.showMessage(hints[tool], 6000)

    def apply_props(self):
        t = self.cur
        if not t:
            return
        c = t.canvas
        c.color = self.color_btn.color
        c.hl_color = self.hl_btn.color
        c.fill_color = self.fill_btn.color if self.fill_cb.isChecked() else None
        c.width_pt = self.width_spin.value()
        c.font_size = self.font_spin.value()
        c.opacity = self.opacity_spin.value() / 100

    def use_stamp(self, k):
        if self.cur:
            self.cur.canvas.stamp_id = k
            self.set_tool(Tool.STAMP)
            self.status.showMessage(_t("Щёлкните, чтобы поставить штамп."), 5000)

    # ================================================================ подписи
    def _fill_sign_menu(self):
        m = self.sign_menu
        m.clear()
        for p in saved_signatures()[:8]:
            a = m.addAction(QIcon(str(p)), "", lambda p=str(p): self.use_signature_file(p))
        m.setStyleSheet("QMenu{icon-size:150px 45px;}")
        if saved_signatures():
            m.addSeparator()
        m.addAction(_t("Создать новую подпись…"), self.new_signature)
        m.addAction(_t("Управление подписями…"), self.manage_signatures)

    def new_signature(self):
        d = SignatureDialog(self)
        if d.exec() and d.result_png:
            self.use_signature_bytes(d.result_png)
            return True
        return False

    def choose_signature(self):
        sigs = saved_signatures()
        if sigs:
            d = ManageSignaturesDialog(self)
            if d.exec() and d.chosen:
                with open(d.chosen, "rb") as f:
                    self._set_sig(f.read())
                return True
            return False
        d = SignatureDialog(self)
        if d.exec() and d.result_png:
            self._set_sig(d.result_png)
            return True
        return False

    def manage_signatures(self):
        d = ManageSignaturesDialog(self)
        if d.exec() and d.chosen:
            self.use_signature_file(d.chosen)

    def use_signature_file(self, path):
        with open(path, "rb") as f:
            self.use_signature_bytes(f.read())

    def use_signature_bytes(self, png):
        if not self.cur:
            QMessageBox.information(self, APP_NAME, _t("Сначала откройте документ."))
            return
        self._set_sig(png)
        self.set_tool(Tool.SIGNATURE)

    def _set_sig(self, png):
        c = self.cur.canvas
        img = QImage.fromData(png, "PNG")
        c.sig_png = png
        c.sig_aspect = img.width() / max(img.height(), 1)
        c.sig_pixmap = QPixmap.fromImage(img)

    def create_certificate(self):
        CreateCertificateDialog(self).exec()

    def manage_trust(self):
        from .dialogs import TrustedCertsDialog
        TrustedCertsDialog(self).exec()

    # ================================================================ печать
    # Операции над PDF (страницы, комментарии, подпись, экспорт, копии) — в студии PDF:
    # dkpreadeditor/studios/pdf (self.pdf, DKP-DEV-001.07).
    def print_doc(self):
        if self.mtab is not None:
            fn = getattr(self.mtab, "print_doc", None)
            return fn() if callable(fn) else None
        if self.ctab:
            self.ctab.print_doc()
            return
        return self.pdf.print_document()

    # ================================================================ текстовые документы
    def undo(self):
        if self.mtab is not None:
            self.mtab.undo()
            self.update_actions()
        elif self.ctab:
            self.ctab.undo()
        elif self.cur:
            self.cur.undo()

    def redo(self):
        if self.mtab is not None:
            self.mtab.redo()
            self.update_actions()
        elif self.ctab:
            self.ctab.redo()
        elif self.cur:
            self.cur.redo()

    def copy(self):
        if self.ctab:
            self.ctab.copy()
        elif self.cur:
            self.cur.canvas.copy_selection()

    def select_all(self):
        if self.ctab:
            self.ctab.select_all()
        elif self.cur:
            self.cur.canvas.select_all_on_page(self.cur.current_page)

    def zoom_step(self, d):
        if self.mtab is not None:
            fn = getattr(self.mtab, "zoom", None)
            if callable(fn):
                fn(d)
        elif self.ctab:
            self.ctab.zoom(d)
        elif self.cur:
            z = self.cur.canvas.zoom
            self.cur.set_zoom(1.0 if d == 0 else z * 1.25 if d > 0 else z / 1.25)

    def text_to_pdf(self):
        ct = self.ctab
        if not ct:
            return
        base = os.path.splitext(ct.path)[0] if ct.path else os.path.join(settings().value("last_dir", ""), _t("Документ"))
        path, _ = QFileDialog.getSaveFileName(self, _t("Сохранить как PDF"), base + ".pdf", "PDF (*.pdf)")
        if not path:
            return
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            ct.export_pdf(path)
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, _t(f"Ошибка:\n{e}"))
            return
        finally:
            QApplication.restoreOverrideCursor()
        if QMessageBox.question(self, APP_NAME, _t(f"PDF сохранён:\n{path}\n\nОткрыть его?")) == QMessageBox.Yes:
            self.open_path(path)

    # ================================================================ проект, автосохранение, история
    def init_project(self, tab):
        if isinstance(tab, BookTab):
            tab.history_dir = None
            return
        if isinstance(tab, LatexTab):
            tab.history_dir = tab.project_dir
        else:
            tab.history_dir = history.default_project_dir(tab.path)
        tab.history_explicit = False
        # исходное состояние — чтобы к нему можно было вернуться. Если истории в папке ещё нет, файл истории
        # не создаётся при открытии: состояние ждёт в памяти первого сохранения (D-034)
        if history.exists_in(tab.history_dir):
            self.record_history(tab, "open")
        else:
            tab.pending_open_snapshot = history.snapshot(self._tab_files(tab))

    @staticmethod
    def _tab_files(tab):
        if isinstance(tab, LatexTab):
            return [info["path"] for info in tab.files.values()]
        if isinstance(tab, BookTab):
            return []
        return [tab.path] if getattr(tab, "path", None) else []

    @staticmethod
    def _flush_open_snapshot(tab, h):
        """Записать отложенное исходное состояние документа (D-034) перед первой версией."""
        pending = getattr(tab, "pending_open_snapshot", None)
        if not pending:
            return
        tab.pending_open_snapshot = None
        for p, data in pending.items():
            try:
                h.record(p, "open", data=data)
            except Exception:
                pass

    def record_history(self, tab, kind="save", paths=None):
        if not settings().value("history/enabled", True, type=bool):
            return
        h = history.for_dir(getattr(tab, "history_dir", None))
        if h is None:
            return
        self._flush_open_snapshot(tab, h)
        for p in paths or self._tab_files(tab):
            try:
                h.record(p, kind)
            except Exception:
                pass

    def apply_autosave_settings(self):
        self.autosaver.apply_settings()
        on = self.autosaver.manager.policy.enabled
        self.autosave_label.setText(_t("Автосохранение: вкл.") if on else _t("Автосохранение: выкл."))

    def _untitled_path(self, tab):
        folder = tab.history_dir
        if isinstance(tab, DocumentTab):
            base, ext = _t("Документ"), ".pdf"
        elif getattr(tab, "rich", False):
            base, ext = _t("Документ"), ".docx"
        else:
            base, ext = _t("Текст"), ".txt"
        path = os.path.join(folder, base + ext)
        n = 2
        while os.path.exists(path):
            path = os.path.join(folder, f"{base} {n}{ext}")
            n += 1
        return path

    def _autosave_tick(self):
        self.autosaver.tick()  # раз в секунду: только флаги «изменён» и надпись счётчика (S-15)

    def autosave_tab(self, tab, kind="auto"):
        """Сохраняет вкладку без вопросов. Возвращает True, если файл записан."""
        return self.autosave_result(tab, kind).saved

    def autosave_result(self, tab, kind="auto") -> AutoSaveResult:
        """Сохранение без вопросов пользователю. Если запись требует подтверждения или грозит потерей
        данных, файл не трогается: пишется черновик восстановления (если студия его поддерживает)."""
        if not getattr(tab, "modified", False):
            return AutoSaveResult(SKIPPED, _t("нет несохранённых изменений"))
        if getattr(tab, "module_tab", False):
            # вкладка подсистемы решает сама: сохранить файл или записать копию восстановления (порт ui 1.1)
            fn = getattr(tab, "autosave_now", None)
            if not callable(fn):
                return AutoSaveResult(SKIPPED, _t("подсистема не поддерживает автосохранение"))
            try:
                outcome, reason = fn()
            except Exception as e:      # noqa: BLE001 — сбой подсистемы не роняет автосохранение
                return AutoSaveResult(FAILED, f"{type(e).__name__}: {e}")
            if outcome == "saved":
                self.refresh_tab_title(tab)
            return AutoSaveResult({"saved": SAVED, "drafted": DRAFTED, "failed": FAILED}.get(outcome, SKIPPED),
                                  reason)
        ok = False
        try:
            if isinstance(tab, DocumentTab):
                path = tab.path
                if not path:
                    if not getattr(tab, "history_explicit", False):
                        return AutoSaveResult(SKIPPED, _t("у документа ещё нет имени файла — сохраните его вручную"))
                    path = self._untitled_path(tab)
                incremental = (tab.doc.name and os.path.normcase(os.path.abspath(tab.doc.name)) ==
                               os.path.normcase(os.path.abspath(path)) and tab.doc.can_save_incrementally())
                if tab.has_signatures() and not incremental:
                    return AutoSaveResult(SKIPPED, _t("подписанный PDF сохраняется только вручную"))
                tab.save_to(path)
                ok = True
            elif isinstance(tab, LatexTab):
                if tab.disk_conflict():
                    tab.sync_with_disk()
                    tab.save(auto=True)  # остальные файлы проекта сохраняются
                    return AutoSaveResult(SKIPPED, _t("файл изменён на диске другой программой — сравните версии"))
                ok = tab.save(auto=True)
            elif isinstance(tab, TextDocTab):
                path = tab.path
                if not path:
                    if not getattr(tab, "history_explicit", False):
                        return self.autosaver.draft_or_skip(tab, _t("у документа ещё нет имени файла"))
                    path = self._untitled_path(tab)
                if tab.readonly_format or not officeio.can_write(path):
                    return self.autosaver.draft_or_skip(tab, _t("формат только для чтения — «Сохранить как»"))
                if getattr(tab, "omml_formulas", 0):
                    # KL-002: формулы Word заменяются текстом только с подтверждения (tab.save)
                    return self.autosaver.draft_or_skip(tab, _t("формулы Word будут заменены текстом — сохраните вручную"))
                if bookio.is_book(path) and bookio.book_ext(path) not in bookio.EDITABLE_BOOK_EXTS:
                    return self.autosaver.draft_or_skip(tab, _t("этот формат книги сохраняется только вручную"))
                if tab.path and tab.disk_conflict():
                    # файл изменён или удалён ИИ-агентом или другой программой: не перезаписывать молча
                    tab.sync_with_disk()
                    return self.autosaver.draft_or_skip(tab, _t("файл изменён на диске другой программой — "
                                                                "сравните версии"))
                ok = tab._write(path, notify=False)
                if not ok:
                    return AutoSaveResult(FAILED, getattr(tab, "last_write_error", "") or _t("ошибка записи"))
                if not tab.path:
                    tab.path = os.path.abspath(path)
                    self.add_recent(tab.path)
            else:
                return AutoSaveResult(SKIPPED, "")
        except Exception as e:
            return AutoSaveResult(FAILED, str(e))
        if not ok:
            return AutoSaveResult(FAILED, _t("ошибка записи"))
        self.record_history(tab, kind)
        self.refresh_tab_title(tab)
        self.autosave_label.setText(_t("Автосохранено ") + time.strftime("%H:%M:%S"))
        return AutoSaveResult(SAVED)

    def _history_target(self):
        t = self.tabs.currentWidget()
        if t is None or isinstance(t, BookTab):
            return None, None
        f = t.current if isinstance(t, LatexTab) else getattr(t, "path", None)
        return t, f

    def choose_project_dir(self):
        t = self.tabs.currentWidget()
        if t is None or isinstance(t, BookTab):
            QMessageBox.information(self, APP_NAME, _t("Откройте документ, для которого нужно выбрать папку проекта."))
            return
        cur = getattr(t, "history_dir", None) or settings().value("last_dir", "")
        folder = QFileDialog.getExistingDirectory(
            self, _t("Папка проекта (здесь хранится история изменений; сейчас: ") + (cur or "—") + ")", cur)
        if not folder:
            return
        t.history_dir = folder
        t.history_explicit = True
        history.remember_project_dir(getattr(t, "path", None), folder)
        self.status.showMessage(_t("Папка проекта: ") + folder, 6000)
        if t.modified:
            self.autosave_tab(t)

    def show_history(self):
        t, f = self._history_target()
        if t is None:
            QMessageBox.information(self, APP_NAME, _t("Откройте документ, чтобы посмотреть историю его изменений."))
            return
        if not f:
            QMessageBox.information(self, APP_NAME, _t("Документ ещё не сохранён — истории пока нет. "
                                                        "Сохраните его или выберите папку проекта."))
            return
        if t.modified:
            self.autosave_tab(t)
        h = history.for_dir(getattr(t, "history_dir", None))
        if h is None:
            QMessageBox.warning(self, APP_NAME, _t("Папка проекта недоступна."))
            return
        self._flush_open_snapshot(t, h)
        history.HistoryDialog(h, f, self, lambda data, t=t, f=f: self._restore_version(t, f, data)).exec()

    def _restore_version(self, tab, file_path, data):
        h = history.for_dir(tab.history_dir)
        if tab.modified:
            self.autosave_tab(tab)
        h.record(file_path, "before-restore")
        try:
            officeio._atomic_bytes(file_path, data)
        except OSError as e:
            QMessageBox.critical(self, APP_NAME, _t(f"Не удалось восстановить версию:\n{e}"))
            return
        h.record(file_path, "restore")
        reopen = tab.main_file if isinstance(tab, LatexTab) else tab.path
        hist_dir, explicit = tab.history_dir, getattr(tab, "history_explicit", False)
        if isinstance(tab, LatexTab):
            for info in tab.files.values():
                info["doc"].setModified(False)
        elif isinstance(tab, TextDocTab):
            tab.editor.document().setModified(False)
        else:
            tab.set_modified(False)
        self.close_tab(self.tabs.indexOf(tab))
        new = self.open_path(reopen)
        if new is not None:
            new.history_dir, new.history_explicit = hist_dir, explicit
            if isinstance(new, LatexTab) and os.path.normcase(file_path) != os.path.normcase(reopen):
                new._switch(file_path)
        self.status.showMessage(_t("Файл восстановлен из истории: ") + os.path.basename(file_path), 6000)

    # ================================================================ прочее
    def read_aloud(self):
        t = self.cur
        ct = self.ctab
        if not t and not ct:
            return
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech
        except ImportError:
            QMessageBox.warning(self, APP_NAME, _t("Модуль синтеза речи недоступен."))
            return
        if self.tts is None:
            self.tts = QTextToSpeech(self)
            for loc in self.tts.availableLocales():
                if loc.language() == QLocale.Russian:
                    self.tts.setLocale(loc)
                    break
        if ct:
            self._say(ct.selected_text() or ct.plain_text())
            return
        self._say(t.canvas.selected_text() or t.doc.load_page(t.current_page).get_text())

    def _say(self, text):
        if not text.strip():
            self.status.showMessage(_t("На странице нет текста для чтения"), 4000)
            return
        self.tts.say(text)

    def stop_reading(self):
        if self.tts:
            self.tts.stop()

    def show_command_palette(self):
        from .shell.palette import CommandPalette
        self._palette = CommandPalette(self)
        self._palette.show()
        self._palette.search.setFocus()
        return self._palette

    def open_settings(self, page=0):
        d = PreferencesDialog(self, page if isinstance(page, int) else 0)
        d.exec()
        if d.language_changed:
            r = QMessageBox.question(self, APP_NAME, _t("Язык интерфейса изменится после перезапуска программы.\n"
                                                     "Перезапустить сейчас?"))
            if r == QMessageBox.Yes:
                self.restart()

    def restart(self):
        import sys
        from PySide6.QtCore import QProcess
        files = [t.path for t in (self.tabs.widget(k) for k in range(self.tabs.count())) if getattr(t, "path", None)]
        if not self.close():
            return
        exe = sys.executable.replace("python.exe", "pythonw.exe") if sys.executable.endswith("python.exe") else sys.executable
        main_py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
        QProcess.startDetached(exe, [main_py] + [f for f in files if os.path.exists(f)])

    def _fill_tools_menu(self):
        m = self.tools_menu
        m.clear()
        ct = self.ctab
        entries = []
        for e in REGISTRY.entries:
            owner = e.owner() if e.owner else None
            if ct is not None:
                if owner is ct or (e.kind == "pdf.main"):
                    entries.append(e)
            elif owner is self:
                entries.append(e)
        REGISTRY.fill_tools_menu(m, entries)
        if not ct and self.cur is None:
            m.addAction(_t("(откройте документ)")).setEnabled(False)
        m.addSeparator()
        m.addAction(_t("Настроить панели инструментов…"), lambda: self.open_settings(2))
        m.addAction(_t("Показать все инструменты"), REGISTRY.reset)
        m.addSeparator()
        m.addAction(self.act_secrets)
        m.addAction(self.act_trust)
        m.addAction(self.act_sandbox)
        m.addAction(self.act_modules)
        m.addAction(self.act_deps)
        m.addSeparator()
        m.addAction(self.act_backup)
        m.addAction(self.act_restore)
        m.addSeparator()
        m.addAction(_t("Настройки…"), self.open_settings)

    def show_secrets(self):
        """Секреты DKP OS: ключи без значений; значения — только в системном хранилище (2I)."""
        from .shell.secrets_ui import SecretsDialog
        dlg = SecretsDialog(self, self.core.secrets)
        dlg.show()
        self._secrets_dlg = dlg
        return dlg

    def show_trusted_publishers(self):
        """Доверенные издатели подписанных пакетов (D-083): решение о доверии принимает только пользователь."""
        from .shell.signing_ui import TrustedPublishersDialog
        dlg = TrustedPublishersDialog(self, self.core.trust)
        dlg.show()
        self._trust_dlg = dlg
        return dlg

    # ------------------------------------------------------------------ подсистемы (S-25 §11, ADR-0019)
    def _init_modules(self):
        from .core.module_host import ProcessModuleHost
        from .core.modules import ModuleManager
        from .shell import audio_panel, court_panel
        bundled = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "modules")
        self.modules = ModuleManager(self.core.storage.data_dir("modules"), bundled_root=bundled,
                                     services_factory=self._module_services, audit=self.core.audit,
                                     process_host=ProcessModuleHost(self.core.sandbox),
                                     host_panels={"dkp-court": court_panel.create,
                                                  "dkp-as": audio_panel.create})
        self._module_ui = {}
        QTimer.singleShot(0, self._activate_modules)

    def _activate_modules(self):
        """Включённые пользователем совместимые подсистемы — после запуска; сбой одной не мешает остальным."""
        try:
            failed = {k: v for k, v in self.modules.activate_enabled().items() if v != "active"}
        except Exception as e:      # noqa: BLE001 — DKP OS работает без подсистем
            failed = {"*": str(e)}
        if failed:
            self.status.showMessage(_t("Не запущены подсистемы: ") + ", ".join(failed), 15000)

    def _module_services(self, manifest, granted, info):
        from .core.grants import MANAGER
        from .core.host import build_host_services
        from .core.tasks import TASKS
        from .shell.modules_ui import ScopedUi

        def ui(mid):
            port = ScopedUi(self, mid)
            self._module_ui[mid] = port
            return port
        return build_host_services(manifest, registry=COMMANDS, bus=BUS, storage=self.core.storage,
                                   permissions=MANAGER, audit=self.core.audit, tasks=TASKS,
                                   workspaces=self.core.workspaces, granted=granted, secrets=self.core.secrets,
                                   sandbox=self.core.sandbox, ui=ui, signing=self.core.trust,
                                   code_root=info.path if getattr(info, "trust", "") == "bundled" else None)

    def show_modules(self):
        """Подсистемы DKP OS: включение с одобрением прав, открытие, отключение, установка, удаление."""
        from .shell.modules_ui import ModulesDialog
        dlg = ModulesDialog(self, self.modules)
        dlg.show()
        self._modules_dlg = dlg
        return dlg

    def open_module_ui(self, mid: str):
        """Панель подсистемы (``entry_widget`` манифеста) в главном окне."""
        from .shell.modules_ui import ScopedUi
        fn = self.modules.widget_factory(mid)
        services = self.modules.services(mid)
        if fn is None or services is None:
            return None
        port = services.ui or self._module_ui.get(mid)
        if port is None:                  # модуль не просил порт ui — панель всё равно принадлежит ему
            port = self._module_ui[mid] = ScopedUi(self, mid)
            self.modules._handles[mid][0].ports.append(port)
        widget = fn(services, self)
        info = self.modules.get(mid).describe()
        return port.add_dock("main", info["name"], widget)

    # ------------------------------------------------------------------ зависимости (S-26)
    def _init_deps(self):
        from .core.deps import DependencyManager
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        try:
            self.deps = DependencyManager(root, audit=self.core.audit,
                                          state_dir=self.core.storage.data_dir("deps"))
        except (OSError, ValueError):
            self.deps = None       # установка без манифеста групп (например, сборка без исходников)
        QTimer.singleShot(0, self._check_dependencies)

    def _check_dependencies(self):
        """После запуска: не хватает обязательных библиотек — предложить установку (вручную ничего не ставится)."""
        if self.deps is None:
            return None
        try:
            missing = self.deps.missing_required()
        except Exception:      # noqa: BLE001 — проверка не мешает запуску
            return None
        if not missing:
            return []
        titles = ", ".join(_t(self.deps.group(g).title) for g in missing)
        if QMessageBox.question(self, APP_NAME, _t("Не хватает библиотек: ") + titles + ". " +
                                _t("Установить сейчас?")) == QMessageBox.Yes:
            self.show_deps()
        return missing

    def show_deps(self):
        """Зависимости DKP OS и подсистем: состояние, план загрузки с лицензиями и размером, установка."""
        from .shell.deps_ui import DependenciesDialog
        if self.deps is None:
            QMessageBox.information(self, APP_NAME, _t("Манифест зависимостей не найден."))
            return None
        dlg = DependenciesDialog(self, self.deps)
        dlg.show()
        self._deps_dlg = dlg
        return dlg

    def show_sandbox(self):
        """Песочницы DKP OS (2N): возможности компьютера, активные и завершённые среды, остановка."""
        from .shell.sandbox_ui import SandboxPanel
        dlg = SandboxPanel(self, self.core.sandbox)
        dlg.show()
        self._sandbox_dlg = dlg
        return dlg

    def refresh_theme(self):
        """Обновляет элементы с цветами, заданными явно (после смены темы)."""
        old = self.welcome
        self.welcome = self._build_welcome()
        self.stack.insertWidget(0, self.welcome)
        self.stack.removeWidget(old)
        old.deleteLater()
        self.stack.setCurrentIndex(1 if self.tabs.count() else 0)
        for k in range(self.tabs.count()):
            t = self.tabs.widget(k)
            if hasattr(t, "refresh_theme"):
                t.refresh_theme()
            elif hasattr(t, "banner"):
                t.banner.setStyleSheet(theme.banner_style())

    def show_manual(self):
        from PySide6.QtWidgets import QTextBrowser
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), _t("ДОКУМЕНТАЦИЯ.md"))
        if not os.path.exists(path):
            QMessageBox.warning(self, APP_NAME, _t(f"Файл руководства не найден:\n{path}"))
            return
        d = QDialog(self)
        d.setWindowTitle(_t(f"{APP_NAME} — руководство пользователя"))
        d.resize(900, 760)
        lay = QVBoxLayout(d)
        tb = QTextBrowser()
        tb.setOpenLinks(False)

        def follow(url):
            if not url.hasFragment() or url.scheme():
                from PySide6.QtGui import QDesktopServices
                QDesktopServices.openUrl(url)
                return
            num = url.fragment().split("-", 1)[0]  # «#12-редактор-latex» -> раздел 12
            b = tb.document().begin()
            while b.isValid():
                if b.blockFormat().headingLevel() == 2 and b.text().startswith(num + "."):
                    tb.verticalScrollBar().setValue(int(tb.document().documentLayout().blockBoundingRect(b).top()))
                    return
                b = b.next()

        tb.anchorClicked.connect(follow)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        tb.document().setDefaultStyleSheet("table { border-collapse: collapse; } td, th { padding: 3px 6px; }")
        tb.setMarkdown(text)
        lay.addWidget(tb)
        d.setModal(False)
        d.show()

    @staticmethod
    def _build_html():
        """Что запущено: версия, канал, коммит (S-28 §1)."""
        from .buildinfo import build_info
        info = build_info()
        commit = info["commit"] or _t("неизвестен (не рабочая копия Git)")
        if info["dirty"]:
            commit += " " + _t("(есть незафиксированные изменения)")
        profile = _t("отдельный профиль") if info["isolated_profile"] else _t("обычный профиль пользователя")
        return (f"<p>{_t('Версия')}: {info['version']}<br>{_t('Канал')}: {info['channel']} ({profile})<br>"
                f"{_t('Коммит')}: <code>{commit}</code></p>")

    def about(self):
        QMessageBox.about(self, _t("О программе"),
                          _t(f"<h3>{APP_NAME} {APP_VERSION}</h3>"
                          "<p>Просмотр, поиск, печать, комментирование, заполнение форм, "
                          "собственноручная и цифровая подпись PDF, работа со страницами.<br>"
                          "Редактирование документов Word/ODT/RTF/HTML и текста, редактор LaTeX, "
                          "чтение и редактирование электронных книг.</p>"
                          f"<p>MuPDF/PyMuPDF {pdfengine.info()['version']}, Qt (PySide6), pyHanko.</p>")
                          + self._build_html()
                          + license_notice_html())
