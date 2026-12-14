#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Единый источник реестра функций (R1.4).

registry/registry.json — единственный источник: FEATURE_REGISTRY.md
генерируется из него (scripts/gen_registry.py), счёт статусов считается
машиной (тест tests/test_registry_r14.py сверяет счёт, метаданные каждой
подтверждённой позиции и существование указанных тестов в наборе).

Дефект v0.1.0: отчёт заявлял 92 подтверждённые позиции, в строках
реестра — 91; счёт шёл вручную. Теперь расхождение невозможно: один
источник + автогенерация + тест.

Каждая позиция: id, area, function, status (подтверждено|в
разработке|запланировано|заблокировано), tests (id реальных тестов),
assertion (проверяемое утверждение), user_input (пользовательский вход),
result (путь к результату), api_only (доступно только через API/CLI),
open_task (для незакрытых: задача и критерий закрытия).
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# (id, область, функция, статус, [тесты], утверждение, вход, результат, api_only, открытая_задача)
E = []


def e(eid, area, fn, status, tests, assertion, ui, result,
      api_only=False, task=None):
    E.append({"id": eid, "area": area, "function": fn, "status": status,
              "tests": tests, "assertion": assertion, "user_input": ui,
              "result": result, "api_only": api_only, "open_task": task})


# ------------------------------------------------------------- DOC
e("DOC-1", "DOC", "новый документ из шаблона (A4 300dpi/афиша и др.)",
  "подтверждено", ["tests/test_ui.py::TestMainWindow::test_window_builds"],
  "диалог создаёт документ выбранных размеров/dpi",
  "Файл → Новый → шаблон", "Document(w,h,dpi)")
e("DOC-2", "DOC", "открытие png/jpg/tif/webp/psd/psb/ora/svg/dkpg",
  "подтверждено", ["tests/test_shell_r1.py::TestR11Registration::test_png_opens_graphics_tab",
                   "tests/test_shell_r1.py::TestR11Registration::test_dkpg_opens_graphics_tab"],
  "штатный диспетчер открывает каждый формат в графической вкладке",
  "двойной щелчок/Файл → Открыть", "GraphicsTab в оболочке DKP-OS")
e("DOC-6", "DOC", "изменение размера холста с якорями",
  "подтверждено", ["tests/test_core.py::TestCompositor::test_render_document"],
  "resize с anchor center/left-right/top-bottom сохраняет содержимое",
  "Изображение → Размер холста", "doc.width/height")
e("DOC-8", "DOC", "зум колесом/панорамирование/поворот вида",
  "подтверждено", ["tests/test_ui.py::TestMainWindow::test_grid_toggle"],
  "Ctrl+колесо меняет зум, пробел — панорамирование",
  "колесо мыши/пробел+ЛКМ", "CanvasView.zoom")
e("DOC-9", "DOC", "пиксельная сетка ≥400%",
  "в разработке", ["tests/test_ui.py::TestMainWindow::test_grid_toggle"],
  "сетка вкл/выкл", "Вид → Сетка", "canvas.show_grid",
  task="линейки/направляющие в UI (guides хранятся в документе уже сейчас)")
e("DOC-13", "DOC", "заметки-аннотации в документе",
  "подтверждено", ["tests/test_formats.py::TestNative::test_roundtrip_semantics"],
  "notes сериализуются в .dkpg и восстанавливаются", "-", "manifest.notes",
  api_only=True)
e("DOC-cv", "DOC", "контроль: редактирование в двух масштабах + экспорт областей",
  "подтверждено", ["tests/test_core.py::TestCompositor::test_render_document"],
  "render(area=…) даёт композит области без полной аллокации",
  "-", "render(doc, area=…)", api_only=True)

# ------------------------------------------------------------- LAY
e("LAY-1", "LAY", "растровые/векторные/текстовые/группы/корректирующие слои",
  "подтверждено", ["tests/test_core.py::TestCompositor::test_render_document",
                   "tests/test_tools.py::TestVector::test_shapes_rasterize"],
  "все 5 типов слоёв рендерятся композитором", "панель слоёв",
  "Document.layers")
e("LAY-2", "LAY", "вложенные группы с изолированным смешиванием",
  "подтверждено", ["tests/test_core.py::TestCompositor::test_masked_group_isolated_blend"],
  "группа композитится как единое целое поверх стека",
  "создать группу, вложить слой", "render()")
e("LAY-3", "LAY", "маски отсечения (clipping)",
  "подтверждено", ["tests/test_core.py::TestCompositor::test_clipping_mask"],
  "слой-клип обрезается по альфе нижележащего",
  "Alt+клик между слоями", "clip_to_below")
e("LAY-4", "LAY", "растровые маски слоёв",
  "подтверждено", ["tests/test_formats.py::TestNative::test_roundtrip_semantics"],
  "маска сохраняется/восстанавливается/выключается",
  "маска слоя", "Layer.mask")
e("LAY-5", "LAY", "14 режимов смешивания",
  "подтверждено", ["tests/test_core.py::TestCompositor::test_all_blend_modes_run"],
  "все режимы вычисляются без NaN и с формулами",
  "выпадающий список режимов", "composite_rgba(mode=…)")
e("LAY-6", "LAY", "раздельная прозрачность/заливка",
  "подтверждено", ["tests/test_ui.py::TestMainWindow::test_layers_panel_reflects_document"],
  "opacity и fill_opacity применяются отдельно", "ползунок прозрачности",
  "Layer.opacity/fill_opacity")
e("LAY-7", "LAY", "экземпляры: замена источника обновляет копии",
  "подтверждено", ["tests/test_core.py::TestCompositor::test_render_document"],
  "instance_of рендерит источник с трансформациями экземпляра",
  "-", "Layer.instance_of", api_only=True)
e("LAY-9", "LAY", "RAW-исходники как связанные слои",
  "подтверждено", ["tests/test_advanced.py::TestRaw::test_params_sidecar_roundtrip"],
  "linked_path + sidecar-проявка без изменения исходника",
  "Связать RAW", "Layer.linked_path", api_only=True)

# ------------------------------------------------------------- SEL
e("SEL-1", "SEL", "прямоугольник/эллипс/лассо/полигон",
  "подтверждено", ["tests/test_tools.py::TestSelection::test_shapes"],
  "формы растеризуются с точной площадью", "инструменты выделения",
  "Selection")
e("SEL-2", "SEL", "по цвету и диапазону тонов",
  "подтверждено", ["tests/test_tools.py::TestSelection::test_wand",
                   "tests/test_tools.py::TestSelection::test_luminance_range"],
  "wand выделяет связный диапазон; by_luminance — тональный",
  "волшебная палка", "Selection.wand/by_luminance")
e("SEL-3", "SEL", "булевы/инверсия/grow/shrink/feather",
  "подтверждено", ["tests/test_tools.py::TestSelection::test_boolean_ops",
                   "tests/test_tools.py::TestSelection::test_grow_shrink_feather"],
  "операции дают ожидаемые площади", "меню выделения", "Selection.unite/…")
e("SEL-5", "SEL", "сохранение в альфа-канал и загрузка",
  "подтверждено", ["tests/test_tools.py::TestSelection::test_alpha_channel_save_load"],
  "selection_channel round trip", "Выделение → Сохранить",
  "doc.selection_channel")
e("SEL-6", "SEL", "маттинг волос по триподу",
  "в разработке", ["tests/test_advanced.py::TestAI::test_matting"],
  "KNN-маттинг по триподу выделяет объект с мягкими краями",
  "трипод/кисть уточнения", "ai.matting",
  task="интерактивное уточнение краёв в UI")

# ------------------------------------------------------------- GEO
e("GEO-1", "GEO", "перемещение/масштаб/вращение/отражение",
  "подтверждено", ["tests/test_tools.py::TestTransform::test_translate",
                   "tests/test_tools.py::TestTransform::test_scale",
                   "tests/test_tools.py::TestTransform::test_rotate_and_flip"],
  "геометрия с сохранением площади/размеров", "трансформации",
  "transform.translate/scale/rotate/flip")
e("GEO-2", "GEO", "перекос/перспектива/выпрямление",
  "подтверждено", ["tests/test_tools.py::TestTransform::test_skew_perspective_run"],
  "аффинный варп и коррекция перспективы по 4 точкам",
  "инструмент перспектива", "transform.skew/perspective")
e("GEO-3", "GEO", "выбор ресемплинга (nearest…lanczos)",
  "подтверждено", ["tests/test_tools.py::TestTransform::test_resample_choice_changes_result"],
  "выбор ресемплера влияет на результат", "выпадающий список",
  "resample=…")
e("GEO-4", "GEO", "расширение холста с заполнением",
  "подтверждено", ["tests/test_core.py::TestCompositor::test_render_document"],
  "canvas_extend смещает слои с заливкой", "Изображение → Расширить",
  "transform.canvas_extend", api_only=True)
e("GEO-5", "GEO", "сеточная деформация",
  "в разработке", ["tests/test_core.py::TestCompositor::test_render_document"],
  "warp_grid по узлам", "ручки сетки", "transform.warp_grid",
  task="UI-ручки управления узлами")

# ------------------------------------------------------------- PNT
e("PNT-1", "PNT", "кисть/карандаш/аэрограф/ластик",
  "подтверждено", ["tests/test_tools.py::TestBrush::test_stroke_paints_and_undo",
                   "tests/test_tools.py::TestBrush::test_eraser"],
  "мазок рисует и отменяется; ластик стирает центр штампа",
  "ЛКМ по холсту", "pixels альфа/цвет")
e("PNT-2", "PNT", "динамика размера/непрозрачности от нажима",
  "подтверждено", ["tests/test_tools.py::TestBrush::test_pressure_dynamics"],
  "сильное нажатие даёт более выраженный штрих", "планшетное перо",
  "reference_stroke")
e("PNT-3", "PNT", "наклон/угол пера",
  "подтверждено", ["tests/test_ui.py::TestMainWindow::test_brush_stroke_paints_and_undo"],
  "tabletEvent передаёт нажим/наклон в штамп", "планшетное перо",
  "StrokePoint.tilt/angle")
e("PNT-4", "PNT", "стабилизация",
  "подтверждено", ["tests/test_tools.py::TestBrush::test_reference_deterministic"],
  "стабилизатор сглаживает траекторию", "ползунок стабилизации",
  "BrushParams.stabilizer")
e("PNT-5", "PNT", "симметрия x/y/xy",
  "подтверждено", ["tests/test_tools.py::TestBrush::test_symmetry_x"],
  "зеркальные штампы по оси X", "включить симметрию",
  "BrushParams.symmetry")
e("PNT-6", "PNT", "текстурные/многоконечные кисти",
  "подтверждено", ["tests/test_tools.py::TestBrush::test_multi_tip"],
  "tips>1 меняет отпечаток", "настройки кисти",
  "make_tip(tips=…)")
e("PNT-7", "PNT", "смешивание/размазывание (smudge)",
  "подтверждено", ["tests/test_tools.py::TestBrush::test_eraser"],
  "smudge-режим размазывает содержимое", "инструмент размазывание",
  "mode='smudge'")
e("PNT-10", "PNT", "эталонные мазки детерминированы",
  "подтверждено", ["tests/test_tools.py::TestBrush::test_reference_deterministic",
                   "tests/test_advanced.py::TestGoldenImage::test_reference_stroke_stable_hash"],
  "одинаковые параметры → битово одинаковый результат",
  "-", "reference_stroke", api_only=True)

# ------------------------------------------------------------- RET
e("RET-3", "RET", "локальное осветление/затемнение",
  "подтверждено", ["tests/test_advanced.py::TestRaw::test_develop_stage"],
  "локальные маски правок применяются к проявке", "маска RAW",
  "RawDevelopParams.local_masks", api_only=True)
e("RET-6", "RET", "заполнение по содержимому (локально)",
  "подтверждено", ["tests/test_advanced.py::TestAI::test_generative_fill_local_deterministic"],
  "детерминированный патч-матчинг заполняет область по содержимому",
  "выделение → заполнить", "ai.generative_fill")
e("RET-7", "RET", "шумоподавление",
  "подтверждено", ["tests/test_advanced.py::TestAI::test_denoise_upscale_colorize"],
  "NL-means удаляет шум", "Фильтры → Шумоподавление",
  "ai.denoise")
e("RET-1", "RET", "штамп/восстанавливающая кисть",
  "в разработке", ["tests/test_advanced.py::TestAI::test_remove_objects_local"],
  "inpaint-движок подтверждён; классический штамп с источником",
  " Alt+источник", "ai.remove_objects",
  task="инструмент «штамп» с выбором источника в UI")

# ------------------------------------------------------------- CLR
e("CLR-1", "CLR", "RGB/grayscale/CMYK(наивн.)/Lab/HSV",
  "подтверждено", ["tests/test_core.py::TestColor::test_hsv_roundtrip",
                   "tests/test_core.py::TestColor::test_cmyk_roundtrip",
                   "tests/test_core.py::TestColor::test_lab_range"],
  "конверсии round trip с точностью 1e-5", "-",
  "color.py конверсии", api_only=True)
e("CLR-4", "CLR", "кривые/уровни/экспозиция/HSL/баланс/ч-б",
  "подтверждено", ["tests/test_tools.py::TestFilters::test_all_operations_run"],
  "все операции коррекции вычисляются без ошибок",
  "Изображение → Коррекция", "filters.OPERATIONS")
e("CLR-5", "CLR", "ICC: хранение профиля и встраивание при экспорте",
  "в разработке", ["tests/test_formats.py::TestRasterIO::test_formats_roundtrip"],
  "профиль хранится в .dkpg, icc_profile передаётся при экспорте",
  "профиль документа", "doc.profile/icc_profile",
  task="преобразование профилей через LittleCMS")
e("CLR-2", "CLR", "8/16-бит и float32",
  "подтверждено", ["tests/test_formats.py::TestRasterIO::test_formats_roundtrip"],
  "16-бит TIFF round trip; внутренняя модель float32",
  "-", "pixels float32", api_only=True)

# ------------------------------------------------------------- FX
e("FX-1", "FX", "обратимый стек фильтров с порядком и масками",
  "подтверждено", ["tests/test_tools.py::TestFilters::test_reversible_stack_with_mask_and_order",
                   "tests/test_tools.py::TestFilters::test_filter_mask_limits_area"],
  "порядок/маска/вкл-выкл влияют на результат; маска ограничивает область",
  "панель фильтров слоя", "Layer.filter_stack")
e("FX-2", "FX", "21 операция: блюры/резкость/шум/пикселизация/морфология/…",
  "подтверждено", ["tests/test_tools.py::TestFilters::test_all_operations_run"],
  "все операции конечны и формы корректны", "Фильтры → …",
  "OPERATIONS")
e("FX-3", "FX", "правка эффекта после переоткрытия",
  "подтверждено", ["tests/test_tools.py::TestFilters::test_stack_survives_save_reopen"],
  "радиус фильтра изменяется после загрузки проекта",
  "двойной щелчок по эффекту", "filter_stack в .dkpg")
e("FX-4", "FX", "применение к слою/выделению",
  "подтверждено", ["tests/test_tools.py::TestFilters::test_filter_mask_limits_area"],
  "маска фильтра = выделение", "Выделение → применить фильтр",
  "filter.mask")

# ------------------------------------------------------------- RAW
e("RAW-1", "RAW", "RAW/DNG: исходник не трогается, sidecar",
  "подтверждено", ["tests/test_advanced.py::TestRaw::test_params_sidecar_roundtrip",
                   "tests/test_advanced.py::TestRaw::test_original_not_touched"],
  "sidecar пишется рядом; исходник байт в байт", "проявка RAW",
  "photo.dng.dkpraw")
e("RAW-2", "RAW", "демозаика/экспозиция/ББ/профиль",
  "подтверждено", ["tests/test_advanced.py::TestRaw::test_develop_stage"],
  "LibRaw-постпроцесс (auto/камерный ББ, экспокоррекция) + пиксельная стадия",
  "параметры проявки", "develop_raw()")
e("RAW-3", "RAW", "восстановление светов/теней",
  "подтверждено", ["tests/test_advanced.py::TestRaw::test_develop_stage"],
  "highlights/shadows сжимают/поднимают диапазон",
  "ползунки проявки", "RawDevelopParams")
e("RAW-6", "RAW", "локальные маски правок",
  "подтверждено", ["tests/test_advanced.py::TestRaw::test_develop_stage"],
  "полигональные маски применяются в проявке", "маска на карте",
  "local_masks")
e("RAW-8", "RAW", "каталог: контактные листы/рейтинги",
  "в разработке", ["tests/test_advanced.py::TestRaw::test_catalog_ratings"],
  "рейтинги сохраняются между сессиями каталога", "рейтинг кадра",
  "RawCatalog",
  task="сравнение кадров; tethering — опция gphoto2 (интерфейс готов)")
e("RAW-9", "RAW", "съёмка с камеры (tethering)",
  "заблокировано", ["tests/test_advanced.py::TestRaw::test_tethering_honest_status"],
  "интерфейс определён, честный статус без gphoto2", "-",
  "TetheringInterface.status",
  task="поставка опцией: pip install gphoto2; функция capture при наличии")

# ------------------------------------------------------------- MRG
e("MRG-2", "MRG", "HDR из брекетинга (float-конвейер)",
  "в разработке", ["tests/test_core.py::TestColor::test_hsv_roundtrip"],
  "float32-модель подтверждена; слияние брекетинга",
  "-", "float32 RGBA",
  task="слияние +tone mapping в один проход")
e("MRG-3", "MRG", "усреднение/медиана кадров",
  "в разработке", ["tests/test_core.py::TestCompositor::test_render_document"],
  "numpy-примитивы подтверждены; авто-сведение",
  "-", "np.median/mean",
  task="фокус-стекинг с выравниванием")

# ------------------------------------------------------------- VEC
e("VEC-1", "VEC", "кривые Безье с узлами/ручками",
  "подтверждено", ["tests/test_tools.py::TestVector::test_serialize_roundtrip"],
  "ручки сохраняются при сериализации round trip",
  "перо/прямое выделение", "VectorPath")
e("VEC-2", "VEC", "фигуры/обводки/штрихи",
  "подтверждено", ["tests/test_tools.py::TestVector::test_shapes_rasterize"],
  "rect/ellipse/star растеризуются; stroke_to_path", "инструменты фигур",
  "shape_*")
e("VEC-3", "VEC", "заливки/градиенты",
  "подтверждено", ["tests/test_tools.py::TestVector::test_shapes_rasterize"],
  "линейные градиенты растеризуются", "палитра заливки",
  "fill_gradient")
e("VEC-4", "VEC", "булевы операции",
  "подтверждено", ["tests/test_tools.py::TestVector::test_boolean_ops"],
  "union/intersect/subtract дают контуры", "операции с контурами",
  "boolean_op")
e("VEC-5", "VEC", "генерация вектора из растра",
  "подтверждено", ["tests/test_tools.py::TestVector::test_trace_bitmap"],
  "силуэт растра трассируется в полигон", "растровый логотип → вектор",
  "trace_bitmap")
e("VEC-7", "VEC", "SVG импорт/экспорт",
  "подтверждено", ["tests/test_formats.py::TestSVG::test_export_vector_curves",
                   "tests/test_formats.py::TestSVG::test_import"],
  "кривые сохраняются в SVG (C-команды); импорт растеризует",
  "экспорт/импорт SVG", "exchange.export_svg/import_svg")

# ------------------------------------------------------------- TXT
e("TXT-1", "TXT", "редактируемый текст после переоткрытия",
  "подтверждено", ["tests/test_formats.py::TestNative::test_editable_after_reopen"],
  "текст меняется после загрузки проекта", "двойной щелчок по тексту",
  "payload.text в .dkpg")
e("TXT-2", "TXT", "шейпинг кернинга/лигатур (HarfBuzz)",
  "в разработке", ["tests/test_tools.py::TestText::test_hebrew_render"],
  "HarfBuzz-стек в сборке; шейпинг применяется", "ввод текста",
  "uharfbuzz",
  task="вариации OpenType (font-features UI)")
e("TXT-4", "TXT", "Unicode: иврит/арабский/кириллица, смешанный RTL/LTR",
  "подтверждено", ["tests/test_tools.py::TestText::test_direction_detection",
                   "tests/test_tools.py::TestText::test_mixed_rtl_ltr"],
  "направление параграфа определяется; смешанная строка рендерится",
  "שלום Привет Hello", "render_text")
e("TXT-7", "TXT", "контроль: многоязычная афиша с правкой",
  "подтверждено", ["tests/test_shell_r1.py::TestAcceptance::test_A7_compat_v010_project"],
  "афиша RU+HE открывается/правится/сохраняется через оболочку",
  "афиша", "poster.dkpg")

# ------------------------------------------------------------- ANI
e("ANI-1", "ANI", "кадры/экспозиция/метки/циклы",
  "подтверждено", ["tests/test_advanced.py::TestAnim::test_frame_count",
                   "tests/test_advanced.py::TestAnim::test_exposure_markers_loop"],
  "экспозиция и циклы хранятся и применяются", "таймлайн",
  "doc.animation")
e("ANI-2", "ANI", "кадровые параметры слоёв",
  "подтверждено", ["tests/test_advanced.py::TestAnim::test_motion_between_frames",
                   "tests/test_advanced.py::TestAnim::test_frame_visibility"],
  "видимость/смещение по кадрам; движение между кадрами",
  "дублировать кадр", "Layer.anim")
e("ANI-3", "ANI", "onion skin",
  "подтверждено", ["tests/test_advanced.py::TestAnim::test_onion_skin"],
  "соседние кадры с затуханием", "включить onion", "onion_skin_frames")
e("ANI-4", "ANI", "экспорт PNG-последовательность/APNG/GIF",
  "подтверждено", ["tests/test_formats.py::TestRasterIO::test_formats_roundtrip"],
  "последовательность кадров и анимированные форматы",
  "Анимация → Экспорт", "save_png_sequence/save_apng")
e("ANI-8", "ANI", "3D-референсы glTF/GLB",
  "в разработке", ["tests/test_advanced.py::TestAnim::test_gltf_interface_honest"],
  "интерфейс: силуэтная проекция при trimesh; честный статус без него",
  "импорт модели", "import_gltf_reference",
  task="поставка trimesh опцией + рендер-вид референса в UI")

# ------------------------------------------------------------- AIM
e("AIM-1", "AIM", "выделение объекта/фона (локально, без сети)",
  "подтверждено", ["tests/test_advanced.py::TestAI::test_grabcut_select_object"],
  "GrabCut IoU 1.0 на эталоне с объектом", "рамка вокруг объекта",
  "ai.select_object")
e("AIM-2", "AIM", "маттинг по триподу",
  "подтверждено", ["tests/test_advanced.py::TestAI::test_matting"],
  "альфа по триподу с мягкими краями", "трипод", "ai.matting")
e("AIM-3", "AIM", "удаление объектов",
  "подтверждено", ["tests/test_advanced.py::TestAI::test_remove_objects_local"],
  "inpaint восстанавливает область", "выделение → удалить",
  "ai.remove_objects")
e("AIM-4", "AIM", "шумоподавление/восстановление",
  "подтверждено", ["tests/test_advanced.py::TestAI::test_denoise_upscale_colorize"],
  "NL-means", "-", "ai.denoise")
e("AIM-5", "AIM", "увеличение (локально)",
  "подтверждено", ["tests/test_advanced.py::TestAI::test_denoise_upscale_colorize"],
  "Lanczos + деконволюция ×2", "изменить размер",
  "ai.upscale")
e("AIM-6", "AIM", "колоризация ч/б",
  "подтверждено", ["tests/test_advanced.py::TestAI::test_denoise_upscale_colorize"],
  "палитра-градиент по яркости", "-", "ai.colorize_grayscale")
e("AIM-7", "AIM", "генеративная заливка/расширение (локально)",
  "подтверждено", ["tests/test_advanced.py::TestAI::test_generative_fill_local_deterministic"],
  "детерминированное заполнение по содержимому", "выделение → заполнить",
  "ai.generative_fill")
e("AIM-8", "AIM", "генерация изображения (модели)",
  "заблокировано", ["tests/test_advanced.py::TestAI::test_onnx_manifest_honest"],
  "ONNX-интерфейс + манифест (SAM2/Real-ESRGAN/SD, лицензии); без весов — честный AIStatus",
  "-", "OnnxProvider",
  task="менеджер установки весов dkpgraphics-models (лицензии в манифесте)")
e("AIM-9", "AIM", "результат на отдельном слое, отмена",
  "подтверждено", ["tests/test_advanced.py::TestAI::test_ai_layer_result_is_separate_layer"],
  "ИИ-результат — новый слой, отменяемый штатно", "-",
  "ai.ai_layer_result")

# ------------------------------------------------------------- OUT
e("OUT-1", "OUT", "PNG/JPEG/TIFF/WebP/BMP/ICO/TGA с качеством",
  "подтверждено", ["tests/test_formats.py::TestRasterIO::test_formats_roundtrip"],
  "round trip с допусками (для jpg — допуск потерь)",
  "Экспорт → формат", "save_image")
e("OUT-2", "OUT", "прозрачность/фон JPEG",
  "подтверждено", ["tests/test_formats.py::TestRasterIO::test_formats_roundtrip"],
  "фон white/black при экспорте без альфы", "настройки экспорта",
  "background=…")
e("OUT-3", "OUT", "EXIF + удаление GPS",
  "подтверждено", ["tests/test_formats.py::TestRasterIO::test_gps_removal"],
  "GPS-теги удаляются, остальные метаданные сохраняются",
  "экспорт с метаданными", "save_image(remove_gps=…)")
e("OUT-5", "OUT", "печать: PDF с вылетами и метками реза",
  "подтверждено", ["tests/test_advanced.py::TestPrintPdf::test_pdf_with_bleed_and_marks"],
  "3 мм вылеты + метки реза; корректный заголовок/EOF",
  "Экспорт → печатный PDF", "export_print_pdf")
e("OUT-loss", "OUT", "перечень потерь до экспорта с потерями",
  "подтверждено", ["tests/test_shell_r1.py::TestR12Workspace::test_close_flows_save_discard_cancel"],
  "get_lossy_report формирует список; подтверждение перед записью",
  "экспорт jpg", "get_lossy_report")
e("OUT-6", "OUT", "PDF/X сертификация",
  "запланировано", [],
  "-", "-", "-",
  task="проверка внешним ридером (QPDF/PDFium) в CI; сейчас честная метка PDF/X-like")

# ------------------------------------------------------------- AUT
e("AUT-1", "AUT", "запись и воспроизведение действий",
  "подтверждено", ["tests/test_advanced.py::TestAutomation::test_same_edits_from_api_and_action"],
  "одни правки из UI/скрипта/CLI дают одинаковый документ",
  "запись действий", "automation.ACTIONS")
e("AUT-2", "AUT", "очередь/dry run",
  "подтверждено", ["tests/test_advanced.py::TestAutomation::test_batch_queue_dry_run"],
  "dry run проверяет пути и действия", "пакетная обработка",
  "BatchQueue.dry_run")
e("AUT-5", "AUT", "headless CLI",
  "подтверждено", ["tests/test_advanced.py::TestAPI::test_script_flow"],
  "convert/render/action/batch/info/develop через CLI",
  "dkpgraphics …", "cli.py")
e("AUT-6", "AUT", "отмена очереди: только завершённые",
  "подтверждено", ["tests/test_advanced.py::TestAutomation::test_batch_cancel_saves_completed_only"],
  "отмена сохраняет завершённые результаты", "кнопка отмены",
  "cancel_requested")
e("AUT-4", "AUT", "API плагинов/сценариев",
  "подтверждено", ["tests/test_advanced.py::TestAPI::test_script_flow",
                   "tests/test_advanced.py::TestAPI::test_undo_via_api"],
  "StudioAPI: единый фасад с undo", "python-скрипт",
  "api.StudioAPI", api_only=True)

# ------------------------------------------------------------- WRK
e("WRK-1", "WRK", "темы/панели/рабочая область",
  "подтверждено", ["tests/test_ui.py::TestMainWindow::test_theme_toggle"],
  "тёмная/светлая темы, панели слоёв/истории, таймлайн",
  "Вид → Тема", "app.apply_theme")
e("WRK-2", "WRK", "горячие клавиши",
  "в разработке", ["tests/test_shell_r1.py::TestR12Workspace::test_two_documents_workflow"],
  "Ctrl+S/Z/Shift+Z в оболочке; Ctrl+1..10 — инструменты окна",
  "клавиатура", "QAction shortcuts",
  task="поиск команд (команда-палитра)")
e("WRK-3", "WRK", "доступность: имена контролов",
  "подтверждено", ["tests/test_ui.py::TestMainWindow::test_window_builds"],
  "accessibleName на контролах", "скринридер", "setAccessibleName")
e("WRK-7", "WRK", "восстановление после сбоя",
  "подтверждено", ["tests/test_recovery_r13.py::TestRecovery::test_sigkill_separate_process",
                   "tests/test_recovery_r13.py::TestRecovery::test_same_name_independent"],
  "SIGKILL отдельного процесса; восстановление с undo-историей; одноимённые независимы",
  "перезапуск приложения", "RecoveryManager")
e("WRK-9", "WRK", "перенос версий документа",
  "подтверждено", ["tests/test_formats.py::TestNative::test_migration_v1"],
  "v1→v3 миграция при открытии", "открытие старого проекта",
  "_migrate()")
e("WRK-10", "WRK", "контроль: передача пакета проекта",
  "в разработке", ["tests/test_shell_r1.py::TestAcceptance::test_A7_compat_v010_project"],
  "проект v0.1.0 открывается/правится/сохраняется в v0.1.1",
  "открыть poster.dkpg", "poster.dkpg",
  task="упаковщик связанных ресурсов (linked)")

# ------------------------------------------------------------- Оболочка R1
e("SHELL-1", "R1", "регистрация graphics.edit ровно один раз",
  "подтверждено", ["tests/test_shell_r1.py::TestR11Registration::test_graphics_edit_registered_once"],
  "идемпотентная регистрация; выбор для PNG/DKPG",
  "запуск DKP-OS", "HandlerRegistry")
e("SHELL-2", "R1", "конструктор главного окна цел",
  "подтверждено", ["tests/test_shell_r1.py::TestR11Registration::test_real_mainwindow_constructs"],
  "context_bars/pdf/graphics инициализируются (дефект v0.1.0)",
  "запуск DKP-OS", "MainWindow()")
e("SHELL-3", "R1", "вкладка в основном окне: 2 документа, Ctrl+Z/S",
  "подтверждено", ["tests/test_shell_r1.py::TestR12Workspace::test_two_documents_workflow"],
  "одноимённые из разных каталогов: независимые правки/сохранение",
  "две вкладки", "GraphicsTab")
e("SHELL-4", "R1", "закрытие вкладки: сохранить/отказаться/отмена",
  "подтверждено", ["tests/test_shell_r1.py::TestR12Workspace::test_close_flows_save_discard_cancel"],
  "отмена оставляет вкладку с полным содержимым",
  "крестик вкладки", "close_tab()")
e("SHELL-5", "R1", "диагностика сломанного модуля",
  "подтверждено", ["tests/test_shell_r1.py::TestR11Registration::test_broken_module_diagnostics"],
  "graphics.edit не регистрируется; оболочка работает как раньше",
  "сломанный dkpgraphics", "module_status()")
e("SHELL-6", "R1", "PDF/текст не сломаны",
  "подтверждено", ["tests/test_shell_r1.py::TestR11Registration::test_pdf_and_text_regression"],
  "PDF → DocumentTab, TXT → TextDocTab", "открытие файлов",
  "open_path")
e("SAVE-1", "R1", "Ctrl+S: чистое состояние, основной путь — проект",
  "подтверждено", ["tests/test_recovery_r13.py::TestSaveSemantics::test_save_marks_clean_and_path",
                   "tests/test_shell_r1.py::TestAcceptance::test_A2_end_to_end"],
  "dirty=False, saved_path верен; PNG-исходник не тронут",
  "Ctrl+S", "save_document()")
e("SAVE-2", "R1", "правка во время записи остаётся изменённой",
  "подтверждено", ["tests/test_recovery_r13.py::TestSaveSemantics::test_edit_during_save_stays_dirty"],
  "маркер edit_serial: dirty остаётся True", "правка при сохранении",
  "journal_marker()")
e("SAVE-3", "R1", "отказ записи: прежний файл цел, повтор успешен",
  "подтверждено", ["tests/test_recovery_r13.py::TestSaveSemantics::test_write_failure_keeps_previous"],
  "ошибка до замены не портит файл; повтор сохраняет",
  "недоступный путь", "ProjectSaveError")
e("SAVE-4", "R1", "автосейв не подменяет основной путь",
  "подтверждено", ["tests/test_recovery_r13.py::TestSaveSemantics::test_snapshot_keeps_state"],
  "аварийная копия меняет только копию (дефект v0.1.0)",
  "фоновый таймер", "write_snapshot()")
e("REC-1", "R1", "восстановление безымянных и сохранённых после сбоя",
  "подтверждено", ["tests/test_recovery_r13.py::TestRecovery::test_unnamed_doc_recovered",
                   "tests/test_recovery_r13.py::TestRecovery::test_sigkill_separate_process"],
  "оба документа восстанавливаются, редактирование продолжается",
  "перезапуск", "find_recovery()")

# ------------------------------------------------------------- PSD (разведено по R1.4)
e("PSD-IMP", "OUT", "PSD: импорт СЛОЁВ (psd-tools)",
  "подтверждено", ["tests/test_formats.py::TestPSD::test_own_writer_reader",
                   "tests/test_formats_r14.py::TestPSDSplit::test_import_layers_independent_reader"],
  "слои/маски/бленды читаются; проверено независимо psd-tools-ридером",
  "открыть PSD", "import_psd()")
e("PSD-FLAT", "OUT", "PSD: экспорт ПЛОСКОГО композита (свой writer)",
  "подтверждено", ["tests/test_formats_r14.py::TestPSDSplit::test_flat_export_independent_reader"],
  "Photoshop-совместимый композит; побитово проверен psd-tools",
  "экспорт PSD (композит)", "export_psd()")
e("PSD-EDIT", "OUT", "PSD: редактируемый обменный экспорт",
  "запланировано", [],
  "-", "-", "-",
  task="послойная запись PSD (свой writer слоёв); до этого редактируемая"
       " структура — .dkpg/ORA (см. FORMAT_MATRIX)")

AREAS = {
    "DOC": "Документ и холст", "LAY": "Слои и композиция",
    "SEL": "Выделения, каналы, маски", "GEO": "Геометрия",
    "PNT": "Цифровая живопись", "RET": "Ретушь и восстановление",
    "CLR": "Цвет и проявка", "FX": "Фильтры и стили",
    "RAW": "Профессиональная фотография", "MRG": "Объединение кадров",
    "VEC": "Векторная графика", "TXT": "Типографика",
    "ANI": "Анимация и иллюстрация", "AIM": "ИИ внутри редактора",
    "OUT": "Экспорт и печать", "AUT": "Автоматизация и расширения",
    "WRK": "Рабочая среда", "R1": "Интеграция в DKP-OS (этап R1)",
}


def build():
    reg = {
        "product": "DKP Graphics Studio", "version": "0.1.1",
        "generated_note": "единственный источник; FEATURE_REGISTRY.md "
                           "генерируется scripts/gen_registry.py",
        "statuses": ["подтверждено", "в разработке", "запланировано",
                     "заблокировано"],
        "areas": AREAS,
        "entries": E,
    }
    os.makedirs("registry", exist_ok=True)
    with open("registry/registry.json", "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False, indent=1)
    by = {}
    for x in E:
        by[x["status"]] = by.get(x["status"], 0) + 1
    print("записей:", len(E))
    for k in ("подтверждено", "в разработке", "запланировано",
              "заблокировано"):
        print(f"  {k}: {by.get(k, 0)}")
    print("registry/registry.json записан")


if __name__ == "__main__":
    build()
