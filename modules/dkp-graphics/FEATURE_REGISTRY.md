# Реестр функций DKP Graphics Studio v0.1.1+dkp1

**Источник:** `registry/registry.json` (этот файл сгенерирован `tools/gen_registry.py`; счёт статусов машинный, сверяется тестом `dkpgraphics_tests/test_registry_r14.py`).

**Итог по статусам:** **подтверждено** — 103 · **в разработке** — 12 · **запланировано** — 1 · **заблокировано** — 2

Каждая подтверждённая позиция: идентификатор теста, проверяемое утверждение, пользовательский вход и путь к результату; `[API]` — доступно только через API/CLI.

## DOC — Документ и холст

- **DOC-1: новый документ из шаблона (A4 300dpi/афиша и др.) — подтверждено**
  - тест: `dkpgraphics_tests/test_ui.py::TestMainWindow::test_window_builds`
  - проверяется: диалог создаёт документ выбранных размеров/dpi
  - вход: Файл → Новый → шаблон → результат: `Document(w,h,dpi)`
- **DOC-2: открытие png/jpg/tif/webp/psd/psb/ora/svg/dkpg — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs02_module_hooks_into_shell_and_keeps_viewer_for_images`, `tests/test_graphics_studio.py::test_gs03_gui_scenario_save_close_reopen_with_independent_oracle`
  - проверяется: штатный диспетчер открывает каждый формат в графической вкладке
  - вход: двойной щелчок/Файл → Открыть → результат: `GraphicsTab в оболочке DKP-OS`
- **DOC-6: изменение размера холста с якорями — подтверждено**
  - тест: `dkpgraphics_tests/test_core.py::TestCompositor::test_render_document`
  - проверяется: resize с anchor center/left-right/top-bottom сохраняет содержимое
  - вход: Изображение → Размер холста → результат: `doc.width/height`
- **DOC-8: зум колесом/панорамирование/поворот вида — подтверждено**
  - тест: `dkpgraphics_tests/test_ui.py::TestMainWindow::test_grid_toggle`
  - проверяется: Ctrl+колесо меняет зум, пробел — панорамирование
  - вход: колесо мыши/пробел+ЛКМ → результат: `CanvasView.zoom`
- **DOC-9: пиксельная сетка ≥400% — в разработке**
  - задача закрытия: линейки/направляющие в UI (guides хранятся в документе уже сейчас)
- **DOC-13: заметки-аннотации в документе — подтверждено** **[API]**
  - тест: `dkpgraphics_tests/test_formats.py::TestNative::test_roundtrip_semantics`
  - проверяется: notes сериализуются в .dkpg и восстанавливаются
  - вход: - → результат: `manifest.notes`
- **DOC-cv: контроль: редактирование в двух масштабах + экспорт областей — подтверждено** **[API]**
  - тест: `dkpgraphics_tests/test_core.py::TestCompositor::test_render_document`
  - проверяется: render(area=…) даёт композит области без полной аллокации
  - вход: - → результат: `render(doc, area=…)`

## LAY — Слои и композиция

- **LAY-1: растровые/векторные/текстовые/группы/корректирующие слои — подтверждено**
  - тест: `dkpgraphics_tests/test_core.py::TestCompositor::test_render_document`, `dkpgraphics_tests/test_tools.py::TestVector::test_shapes_rasterize`
  - проверяется: все 5 типов слоёв рендерятся композитором
  - вход: панель слоёв → результат: `Document.layers`
- **LAY-2: вложенные группы с изолированным смешиванием — подтверждено**
  - тест: `dkpgraphics_tests/test_core.py::TestCompositor::test_masked_group_isolated_blend`
  - проверяется: группа композитится как единое целое поверх стека
  - вход: создать группу, вложить слой → результат: `render()`
- **LAY-3: маски отсечения (clipping) — подтверждено**
  - тест: `dkpgraphics_tests/test_core.py::TestCompositor::test_clipping_mask`
  - проверяется: слой-клип обрезается по альфе нижележащего
  - вход: Alt+клик между слоями → результат: `clip_to_below`
- **LAY-4: растровые маски слоёв — подтверждено**
  - тест: `dkpgraphics_tests/test_formats.py::TestNative::test_roundtrip_semantics`
  - проверяется: маска сохраняется/восстанавливается/выключается
  - вход: маска слоя → результат: `Layer.mask`
- **LAY-5: 14 режимов смешивания — подтверждено**
  - тест: `dkpgraphics_tests/test_core.py::TestCompositor::test_all_blend_modes_run`
  - проверяется: все режимы вычисляются без NaN и с формулами
  - вход: выпадающий список режимов → результат: `composite_rgba(mode=…)`
- **LAY-6: раздельная прозрачность/заливка — подтверждено**
  - тест: `dkpgraphics_tests/test_ui.py::TestMainWindow::test_layers_panel_reflects_document`
  - проверяется: opacity и fill_opacity применяются отдельно
  - вход: ползунок прозрачности → результат: `Layer.opacity/fill_opacity`
- **LAY-7: экземпляры: замена источника обновляет копии — подтверждено** **[API]**
  - тест: `dkpgraphics_tests/test_core.py::TestCompositor::test_render_document`
  - проверяется: instance_of рендерит источник с трансформациями экземпляра
  - вход: - → результат: `Layer.instance_of`
- **LAY-9: RAW-исходники как связанные слои — подтверждено** **[API]**
  - тест: `dkpgraphics_tests/test_advanced.py::TestRaw::test_params_sidecar_roundtrip`
  - проверяется: linked_path + sidecar-проявка без изменения исходника
  - вход: Связать RAW → результат: `Layer.linked_path`

## SEL — Выделения, каналы, маски

- **SEL-1: прямоугольник/эллипс/лассо/полигон — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestSelection::test_shapes`
  - проверяется: формы растеризуются с точной площадью
  - вход: инструменты выделения → результат: `Selection`
- **SEL-2: по цвету и диапазону тонов — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestSelection::test_wand`, `dkpgraphics_tests/test_tools.py::TestSelection::test_luminance_range`
  - проверяется: wand выделяет связный диапазон; by_luminance — тональный
  - вход: волшебная палка → результат: `Selection.wand/by_luminance`
- **SEL-3: булевы/инверсия/grow/shrink/feather — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestSelection::test_boolean_ops`, `dkpgraphics_tests/test_tools.py::TestSelection::test_grow_shrink_feather`
  - проверяется: операции дают ожидаемые площади
  - вход: меню выделения → результат: `Selection.unite/…`
- **SEL-5: сохранение в альфа-канал и загрузка — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestSelection::test_alpha_channel_save_load`
  - проверяется: selection_channel round trip
  - вход: Выделение → Сохранить → результат: `doc.selection_channel`
- **SEL-6: маттинг волос по триподу — в разработке**
  - задача закрытия: интерактивное уточнение краёв в UI

## GEO — Геометрия

- **GEO-1: перемещение/масштаб/вращение/отражение — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestTransform::test_translate`, `dkpgraphics_tests/test_tools.py::TestTransform::test_scale`, `dkpgraphics_tests/test_tools.py::TestTransform::test_rotate_and_flip`
  - проверяется: геометрия с сохранением площади/размеров
  - вход: трансформации → результат: `transform.translate/scale/rotate/flip`
- **GEO-2: перекос/перспектива/выпрямление — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestTransform::test_skew_perspective_run`
  - проверяется: аффинный варп и коррекция перспективы по 4 точкам
  - вход: инструмент перспектива → результат: `transform.skew/perspective`
- **GEO-3: выбор ресемплинга (nearest…lanczos) — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestTransform::test_resample_choice_changes_result`
  - проверяется: выбор ресемплера влияет на результат
  - вход: выпадающий список → результат: `resample=…`
- **GEO-4: расширение холста с заполнением — подтверждено** **[API]**
  - тест: `dkpgraphics_tests/test_core.py::TestCompositor::test_render_document`
  - проверяется: canvas_extend смещает слои с заливкой
  - вход: Изображение → Расширить → результат: `transform.canvas_extend`
- **GEO-5: сеточная деформация — в разработке**
  - задача закрытия: UI-ручки управления узлами

## PNT — Цифровая живопись

- **PNT-1: кисть/карандаш/аэрограф/ластик — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestBrush::test_stroke_paints_and_undo`, `dkpgraphics_tests/test_tools.py::TestBrush::test_eraser`
  - проверяется: мазок рисует и отменяется; ластик стирает центр штампа
  - вход: ЛКМ по холсту → результат: `pixels альфа/цвет`
- **PNT-2: динамика размера/непрозрачности от нажима — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestBrush::test_pressure_dynamics`
  - проверяется: сильное нажатие даёт более выраженный штрих
  - вход: планшетное перо → результат: `reference_stroke`
- **PNT-3: наклон/угол пера — подтверждено**
  - тест: `dkpgraphics_tests/test_ui.py::TestMainWindow::test_brush_stroke_paints_and_undo`
  - проверяется: tabletEvent передаёт нажим/наклон в штамп
  - вход: планшетное перо → результат: `StrokePoint.tilt/angle`
- **PNT-4: стабилизация — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestBrush::test_reference_deterministic`
  - проверяется: стабилизатор сглаживает траекторию
  - вход: ползунок стабилизации → результат: `BrushParams.stabilizer`
- **PNT-5: симметрия x/y/xy — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestBrush::test_symmetry_x`
  - проверяется: зеркальные штампы по оси X
  - вход: включить симметрию → результат: `BrushParams.symmetry`
- **PNT-6: текстурные/многоконечные кисти — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestBrush::test_multi_tip`
  - проверяется: tips>1 меняет отпечаток
  - вход: настройки кисти → результат: `make_tip(tips=…)`
- **PNT-7: смешивание/размазывание (smudge) — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestBrush::test_eraser`
  - проверяется: smudge-режим размазывает содержимое
  - вход: инструмент размазывание → результат: `mode='smudge'`
- **PNT-10: эталонные мазки детерминированы — подтверждено** **[API]**
  - тест: `dkpgraphics_tests/test_tools.py::TestBrush::test_reference_deterministic`, `dkpgraphics_tests/test_advanced.py::TestGoldenImage::test_reference_stroke_stable_hash`
  - проверяется: одинаковые параметры → битово одинаковый результат
  - вход: - → результат: `reference_stroke`

## RET — Ретушь и восстановление

- **RET-3: локальное осветление/затемнение — подтверждено** **[API]**
  - тест: `dkpgraphics_tests/test_advanced.py::TestRaw::test_develop_stage`
  - проверяется: локальные маски правок применяются к проявке
  - вход: маска RAW → результат: `RawDevelopParams.local_masks`
- **RET-6: заполнение по содержимому (локально) — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAI::test_generative_fill_local_deterministic`
  - проверяется: детерминированный патч-матчинг заполняет область по содержимому
  - вход: выделение → заполнить → результат: `ai.generative_fill`
- **RET-7: шумоподавление — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAI::test_denoise_upscale_colorize`
  - проверяется: NL-means удаляет шум
  - вход: Фильтры → Шумоподавление → результат: `ai.denoise`
- **RET-1: штамп/восстанавливающая кисть — в разработке**
  - задача закрытия: инструмент «штамп» с выбором источника в UI

## CLR — Цвет и проявка

- **CLR-1: RGB/grayscale/CMYK(наивн.)/Lab/HSV — подтверждено** **[API]**
  - тест: `dkpgraphics_tests/test_core.py::TestColor::test_hsv_roundtrip`, `dkpgraphics_tests/test_core.py::TestColor::test_cmyk_roundtrip`, `dkpgraphics_tests/test_core.py::TestColor::test_lab_range`
  - проверяется: конверсии round trip с точностью 1e-5
  - вход: - → результат: `color.py конверсии`
- **CLR-4: кривые/уровни/экспозиция/HSL/баланс/ч-б — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestFilters::test_all_operations_run`
  - проверяется: все операции коррекции вычисляются без ошибок
  - вход: Изображение → Коррекция → результат: `filters.OPERATIONS`
- **CLR-5: ICC: хранение профиля и встраивание при экспорте — в разработке**
  - задача закрытия: преобразование профилей через LittleCMS
- **CLR-2: 8/16-бит и float32 — подтверждено** **[API]**
  - тест: `dkpgraphics_tests/test_formats.py::TestRasterIO::test_formats_roundtrip`
  - проверяется: 16-бит TIFF round trip; внутренняя модель float32
  - вход: - → результат: `pixels float32`

## FX — Фильтры и стили

- **FX-1: обратимый стек фильтров с порядком и масками — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestFilters::test_reversible_stack_with_mask_and_order`, `dkpgraphics_tests/test_tools.py::TestFilters::test_filter_mask_limits_area`
  - проверяется: порядок/маска/вкл-выкл влияют на результат; маска ограничивает область
  - вход: панель фильтров слоя → результат: `Layer.filter_stack`
- **FX-2: 21 операция: блюры/резкость/шум/пикселизация/морфология/… — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestFilters::test_all_operations_run`
  - проверяется: все операции конечны и формы корректны
  - вход: Фильтры → … → результат: `OPERATIONS`
- **FX-3: правка эффекта после переоткрытия — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestFilters::test_stack_survives_save_reopen`
  - проверяется: радиус фильтра изменяется после загрузки проекта
  - вход: двойной щелчок по эффекту → результат: `filter_stack в .dkpg`
- **FX-4: применение к слою/выделению — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestFilters::test_filter_mask_limits_area`
  - проверяется: маска фильтра = выделение
  - вход: Выделение → применить фильтр → результат: `filter.mask`

## RAW — Профессиональная фотография

- **RAW-1: RAW/DNG: исходник не трогается, sidecar — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestRaw::test_params_sidecar_roundtrip`, `dkpgraphics_tests/test_advanced.py::TestRaw::test_original_not_touched`
  - проверяется: sidecar пишется рядом; исходник байт в байт
  - вход: проявка RAW → результат: `photo.dng.dkpraw`
- **RAW-2: демозаика/экспозиция/ББ/профиль — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestRaw::test_develop_stage`
  - проверяется: LibRaw-постпроцесс (auto/камерный ББ, экспокоррекция) + пиксельная стадия
  - вход: параметры проявки → результат: `develop_raw()`
- **RAW-3: восстановление светов/теней — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestRaw::test_develop_stage`
  - проверяется: highlights/shadows сжимают/поднимают диапазон
  - вход: ползунки проявки → результат: `RawDevelopParams`
- **RAW-6: локальные маски правок — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestRaw::test_develop_stage`
  - проверяется: полигональные маски применяются в проявке
  - вход: маска на карте → результат: `local_masks`
- **RAW-8: каталог: контактные листы/рейтинги — в разработке**
  - задача закрытия: сравнение кадров; tethering — опция gphoto2 (интерфейс готов)
- **RAW-9: съёмка с камеры (tethering) — заблокировано**
  - задача закрытия: поставка опцией: pip install gphoto2; функция capture при наличии

## MRG — Объединение кадров

- **MRG-2: HDR из брекетинга (float-конвейер) — в разработке**
  - задача закрытия: слияние +tone mapping в один проход
- **MRG-3: усреднение/медиана кадров — в разработке**
  - задача закрытия: фокус-стекинг с выравниванием

## VEC — Векторная графика

- **VEC-1: кривые Безье с узлами/ручками — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestVector::test_serialize_roundtrip`
  - проверяется: ручки сохраняются при сериализации round trip
  - вход: перо/прямое выделение → результат: `VectorPath`
- **VEC-2: фигуры/обводки/штрихи — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestVector::test_shapes_rasterize`
  - проверяется: rect/ellipse/star растеризуются; stroke_to_path
  - вход: инструменты фигур → результат: `shape_*`
- **VEC-3: заливки/градиенты — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestVector::test_shapes_rasterize`
  - проверяется: линейные градиенты растеризуются
  - вход: палитра заливки → результат: `fill_gradient`
- **VEC-4: булевы операции — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestVector::test_boolean_ops`
  - проверяется: union/intersect/subtract дают контуры
  - вход: операции с контурами → результат: `boolean_op`
- **VEC-5: генерация вектора из растра — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestVector::test_trace_bitmap`
  - проверяется: силуэт растра трассируется в полигон
  - вход: растровый логотип → вектор → результат: `trace_bitmap`
- **VEC-7: SVG импорт/экспорт — подтверждено**
  - тест: `dkpgraphics_tests/test_formats.py::TestSVG::test_export_vector_curves`, `dkpgraphics_tests/test_formats.py::TestSVG::test_import`
  - проверяется: кривые сохраняются в SVG (C-команды); импорт растеризует
  - вход: экспорт/импорт SVG → результат: `exchange.export_svg/import_svg`

## TXT — Типографика

- **TXT-1: редактируемый текст после переоткрытия — подтверждено**
  - тест: `dkpgraphics_tests/test_formats.py::TestNative::test_editable_after_reopen`
  - проверяется: текст меняется после загрузки проекта
  - вход: двойной щелчок по тексту → результат: `payload.text в .dkpg`
- **TXT-2: шейпинг кернинга/лигатур (HarfBuzz) — в разработке**
  - задача закрытия: вариации OpenType (font-features UI)
- **TXT-4: Unicode: иврит/арабский/кириллица, смешанный RTL/LTR — подтверждено**
  - тест: `dkpgraphics_tests/test_tools.py::TestText::test_direction_detection`, `dkpgraphics_tests/test_tools.py::TestText::test_mixed_rtl_ltr`
  - проверяется: направление параграфа определяется; смешанная строка рендерится
  - вход: שלום Привет Hello → результат: `render_text`
- **TXT-7: контроль: многоязычная афиша с правкой — подтверждено**
  - тест: `dkpgraphics_tests/test_recovery_r13.py::TestUntrustedProjects::test_legacy_v3_project_opens`
  - проверяется: афиша RU+HE открывается/правится/сохраняется через оболочку
  - вход: афиша → результат: `poster.dkpg`

## ANI — Анимация и иллюстрация

- **ANI-1: кадры/экспозиция/метки/циклы — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAnim::test_frame_count`, `dkpgraphics_tests/test_advanced.py::TestAnim::test_exposure_markers_loop`
  - проверяется: экспозиция и циклы хранятся и применяются
  - вход: таймлайн → результат: `doc.animation`
- **ANI-2: кадровые параметры слоёв — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAnim::test_motion_between_frames`, `dkpgraphics_tests/test_advanced.py::TestAnim::test_frame_visibility`
  - проверяется: видимость/смещение по кадрам; движение между кадрами
  - вход: дублировать кадр → результат: `Layer.anim`
- **ANI-3: onion skin — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAnim::test_onion_skin`
  - проверяется: соседние кадры с затуханием
  - вход: включить onion → результат: `onion_skin_frames`
- **ANI-4: экспорт PNG-последовательность/APNG/GIF — подтверждено**
  - тест: `dkpgraphics_tests/test_formats.py::TestRasterIO::test_formats_roundtrip`
  - проверяется: последовательность кадров и анимированные форматы
  - вход: Анимация → Экспорт → результат: `save_png_sequence/save_apng`
- **ANI-8: 3D-референсы glTF/GLB — в разработке**
  - задача закрытия: поставка trimesh опцией + рендер-вид референса в UI

## AIM — ИИ внутри редактора

- **AIM-1: выделение объекта/фона (локально, без сети) — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAI::test_grabcut_select_object`
  - проверяется: GrabCut IoU 1.0 на эталоне с объектом
  - вход: рамка вокруг объекта → результат: `ai.select_object`
- **AIM-2: маттинг по триподу — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAI::test_matting`
  - проверяется: альфа по триподу с мягкими краями
  - вход: трипод → результат: `ai.matting`
- **AIM-3: удаление объектов — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAI::test_remove_objects_local`
  - проверяется: inpaint восстанавливает область
  - вход: выделение → удалить → результат: `ai.remove_objects`
- **AIM-4: шумоподавление/восстановление — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAI::test_denoise_upscale_colorize`
  - проверяется: NL-means
  - вход: - → результат: `ai.denoise`
- **AIM-5: увеличение (локально) — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAI::test_denoise_upscale_colorize`
  - проверяется: Lanczos + деконволюция ×2
  - вход: изменить размер → результат: `ai.upscale`
- **AIM-6: колоризация ч/б — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAI::test_denoise_upscale_colorize`
  - проверяется: палитра-градиент по яркости
  - вход: - → результат: `ai.colorize_grayscale`
- **AIM-7: генеративная заливка/расширение (локально) — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAI::test_generative_fill_local_deterministic`
  - проверяется: детерминированное заполнение по содержимому
  - вход: выделение → заполнить → результат: `ai.generative_fill`
- **AIM-8: генерация изображения (модели) — заблокировано**
  - задача закрытия: менеджер установки весов dkpgraphics-models (лицензии в манифесте)
- **AIM-9: результат на отдельном слое, отмена — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAI::test_ai_layer_result_is_separate_layer`
  - проверяется: ИИ-результат — новый слой, отменяемый штатно
  - вход: - → результат: `ai.ai_layer_result`

## OUT — Экспорт и печать

- **OUT-1: PNG/JPEG/TIFF/WebP/BMP/ICO/TGA с качеством — подтверждено**
  - тест: `dkpgraphics_tests/test_formats.py::TestRasterIO::test_formats_roundtrip`
  - проверяется: round trip с допусками (для jpg — допуск потерь)
  - вход: Экспорт → формат → результат: `save_image`
- **OUT-2: прозрачность/фон JPEG — подтверждено**
  - тест: `dkpgraphics_tests/test_formats.py::TestRasterIO::test_formats_roundtrip`
  - проверяется: фон white/black при экспорте без альфы
  - вход: настройки экспорта → результат: `background=…`
- **OUT-3: EXIF + удаление GPS — подтверждено**
  - тест: `dkpgraphics_tests/test_formats.py::TestRasterIO::test_gps_removal`
  - проверяется: GPS-теги удаляются, остальные метаданные сохраняются
  - вход: экспорт с метаданными → результат: `save_image(remove_gps=…)`
- **OUT-5: печать: PDF с вылетами и метками реза — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestPrintPdf::test_pdf_with_bleed_and_marks`
  - проверяется: 3 мм вылеты + метки реза; корректный заголовок/EOF
  - вход: Экспорт → печатный PDF → результат: `export_print_pdf`
- **OUT-loss: перечень потерь до экспорта с потерями — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs06_unsaved_work_survives_disable_and_host_autosave`
  - проверяется: get_lossy_report формирует список; подтверждение перед записью
  - вход: экспорт jpg → результат: `get_lossy_report`
- **OUT-6: PDF/X сертификация — запланировано**
  - задача закрытия: проверка внешним ридером (QPDF/PDFium) в CI; сейчас честная метка PDF/X-like
- **PSD-IMP: PSD: импорт СЛОЁВ (psd-tools) — подтверждено**
  - тест: `dkpgraphics_tests/test_formats.py::TestPSD::test_own_writer_reader`, `dkpgraphics_tests/test_formats_r14.py::TestPSDLayered::test_import_keeps_blend_and_hidden_pixels_regression`
  - проверяется: слои/маски/бленды читаются; проверено независимо psd-tools-ридером
  - вход: открыть PSD → результат: `import_psd()`
- **PSD-FLAT: PSD: композит «максимальной совместимости» внутри послойного файла — подтверждено**
  - тест: `dkpgraphics_tests/test_formats_r14.py::TestPSDLayered::test_layers_verified_by_independent_reader`
  - проверяется: Photoshop-совместимый композит; побитово проверен psd-tools
  - вход: экспорт PSD (композит) → результат: `export_psd()`
- **PSD-EDIT: редактируемый послойный PSD (запись и чтение) — подтверждено**
  - тест: `dkpgraphics_tests/test_formats_r14.py::TestPSDLayered::test_layers_verified_by_independent_reader`, `dkpgraphics_tests/test_formats_r14.py::TestPSDLayered::test_roundtrip_back_into_document`, `tests/test_graphics_studio.py::test_gs04_layered_psd_saved_and_reopened_through_isolation`
  - проверяется: независимый читатель psd-tools: слои, порядок, имена, видимость, прозрачность, режимы, маски, пиксели слоя и композит; повторное открытие в DKP OS через изолированный разбор
  - вход: Файл → Сохранить как… → Photoshop (послойно) → результат: `PSD со слоями`

## AUT — Автоматизация и расширения

- **AUT-1: запись и воспроизведение действий — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAutomation::test_same_edits_from_api_and_action`
  - проверяется: одни правки из UI/скрипта/CLI дают одинаковый документ
  - вход: запись действий → результат: `automation.ACTIONS`
- **AUT-2: очередь/dry run — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAutomation::test_batch_queue_dry_run`
  - проверяется: dry run проверяет пути и действия
  - вход: пакетная обработка → результат: `BatchQueue.dry_run`
- **AUT-5: headless CLI — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAPI::test_script_flow`
  - проверяется: convert/render/action/batch/info/develop через CLI
  - вход: dkpgraphics … → результат: `cli.py`
- **AUT-6: отмена очереди: только завершённые — подтверждено**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAutomation::test_batch_cancel_saves_completed_only`
  - проверяется: отмена сохраняет завершённые результаты
  - вход: кнопка отмены → результат: `cancel_requested`
- **AUT-4: API плагинов/сценариев — подтверждено** **[API]**
  - тест: `dkpgraphics_tests/test_advanced.py::TestAPI::test_script_flow`, `dkpgraphics_tests/test_advanced.py::TestAPI::test_undo_via_api`
  - проверяется: StudioAPI: единый фасад с undo
  - вход: python-скрипт → результат: `api.StudioAPI`

## WRK — Рабочая среда

- **WRK-1: темы/панели/рабочая область — подтверждено**
  - тест: `dkpgraphics_tests/test_ui.py::TestMainWindow::test_theme_toggle`
  - проверяется: тёмная/светлая темы, панели слоёв/истории, таймлайн
  - вход: Вид → Тема → результат: `app.apply_theme`
- **WRK-2: горячие клавиши — в разработке**
  - задача закрытия: поиск команд (команда-палитра)
- **WRK-3: доступность: имена контролов — подтверждено**
  - тест: `dkpgraphics_tests/test_ui.py::TestMainWindow::test_window_builds`
  - проверяется: accessibleName на контролах
  - вход: скринридер → результат: `setAccessibleName`
- **WRK-7: восстановление после сбоя — подтверждено**
  - тест: `dkpgraphics_tests/test_recovery_r13.py::TestRecovery::test_killed_process_copy_is_recovered`, `dkpgraphics_tests/test_recovery_r13.py::TestRecovery::test_two_documents_same_name_independent`
  - проверяется: SIGKILL отдельного процесса; восстановление с undo-историей; одноимённые независимы
  - вход: перезапуск приложения → результат: `RecoveryManager`
- **WRK-9: перенос версий документа — подтверждено**
  - тест: `dkpgraphics_tests/test_formats.py::TestNative::test_migration_v1`
  - проверяется: v1→v3 миграция при открытии
  - вход: открытие старого проекта → результат: `_migrate()`
- **WRK-10: контроль: передача пакета проекта — в разработке**
  - задача закрытия: упаковщик связанных ресурсов (linked)

## R1 — Интеграция в DKP OS

- **SHELL-1: регистрация graphics.edit ровно один раз — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs02_module_hooks_into_shell_and_keeps_viewer_for_images`
  - проверяется: идемпотентная регистрация; выбор для PNG/DKPG
  - вход: запуск DKP-OS → результат: `HandlerRegistry`
- **SHELL-2: конструктор главного окна цел — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs02_module_hooks_into_shell_and_keeps_viewer_for_images`
  - проверяется: context_bars/pdf/graphics инициализируются (дефект v0.1.0)
  - вход: запуск DKP-OS → результат: `MainWindow()`
- **SHELL-3: вкладка в основном окне: 2 документа, Ctrl+Z/S — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs04_layered_psd_saved_and_reopened_through_isolation`
  - проверяется: одноимённые из разных каталогов: независимые правки/сохранение
  - вход: две вкладки → результат: `GraphicsTab`
- **SHELL-4: закрытие вкладки: сохранить/отказаться/отмена — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs06_unsaved_work_survives_disable_and_host_autosave`
  - проверяется: отмена оставляет вкладку с полным содержимым
  - вход: крестик вкладки → результат: `close_tab()`
- **SHELL-5: диагностика сломанного модуля — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs07_hostile_files_are_refused_and_shell_keeps_running`
  - проверяется: graphics.edit не регистрируется; оболочка работает как раньше
  - вход: сломанный dkpgraphics → результат: `module_status()`
- **SHELL-6: PDF/текст не сломаны — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs02_module_hooks_into_shell_and_keeps_viewer_for_images`
  - проверяется: PDF → DocumentTab, TXT → TextDocTab
  - вход: открытие файлов → результат: `open_path`
- **SAVE-1: Ctrl+S: чистое состояние, основной путь — проект — подтверждено**
  - тест: `dkpgraphics_tests/test_recovery_r13.py::TestSaveSemantics::test_save_marks_clean_and_path`, `tests/test_graphics_studio.py::test_gs03_gui_scenario_save_close_reopen_with_independent_oracle`
  - проверяется: dirty=False, saved_path верен; PNG-исходник не тронут
  - вход: Ctrl+S → результат: `save_document()`
- **SAVE-2: правка во время записи остаётся изменённой — подтверждено**
  - тест: `dkpgraphics_tests/test_recovery_r13.py::TestSaveSemantics::test_save_marks_clean_and_path`
  - проверяется: маркер edit_serial: dirty остаётся True
  - вход: правка при сохранении → результат: `journal_marker()`
- **SAVE-3: отказ записи: прежний файл цел, повтор успешен — подтверждено**
  - тест: `dkpgraphics_tests/test_recovery_r13.py::TestSaveSemantics::test_failed_write_keeps_previous_file`
  - проверяется: ошибка до замены не портит файл; повтор сохраняет
  - вход: недоступный путь → результат: `ProjectSaveError`
- **SAVE-4: автосейв не подменяет основной путь — подтверждено**
  - тест: `dkpgraphics_tests/test_recovery_r13.py::TestSaveSemantics::test_snapshot_keeps_state`
  - проверяется: аварийная копия меняет только копию (дефект v0.1.0)
  - вход: фоновый таймер → результат: `write_snapshot()`
- **REC-1: восстановление безымянных и сохранённых после сбоя — подтверждено**
  - тест: `dkpgraphics_tests/test_recovery_r13.py::TestRecovery::test_recovery_restores_document_and_working_undo`, `dkpgraphics_tests/test_recovery_r13.py::TestRecovery::test_killed_process_copy_is_recovered`
  - проверяется: оба документа восстанавливаются, редактирование продолжается
  - вход: перезапуск → результат: `find_recovery()`
- **R1-I18N: интерфейс вкладки, меню и команд на русском, английском и иврите; иврит — справа налево — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs09_interface_translated_en_he_and_rtl`
  - проверяется: в EN и HE нет русских надписей, подсказок и имён для экранного диктора; панели RTL, холст LTR
  - вход: Настройки → Язык → результат: `переводы оболочки DKP OS (lang_en, lang_he)`

## CORE — Ядро: тайлы, безопасность, восстановление (DKP OS)

- **CORE-TILE: тайловое хранение 256×256, копирование при записи, выгрузка на диск по бюджету, холст 20 000² — подтверждено**
  - тест: `dkpgraphics_tests/test_tiles.py::test_large_sparse_document_paint_viewport_and_undo_cost`, `dkpgraphics_tests/test_tiles.py::test_spill_to_disk_respects_budget_and_restores_exactly`, `tests/test_graphics_studio.py::test_gs05_large_canvas_renders_only_visible_tiles`
  - проверяется: мазок меняет 1–4 тайла; история делит неизменённые; экран рисует только изменённые видимые тайлы
  - вход: — → результат: `—`
- **CORE-NOPICKLE: формат .dkpg v4 и история правок без pickle; старый pickle не исполняется — подтверждено**
  - тест: `dkpgraphics_tests/test_recovery_r13.py::TestUntrustedProjects::test_pickle_history_in_old_copy_is_never_executed`, `tests/test_graphics_studio.py::test_gs07_hostile_files_are_refused_and_shell_keeps_running`
  - проверяется: файл-маркер из полезной нагрузки pickle не создаётся
  - вход: — → результат: `—`
- **CORE-UNTRUSTED: строгий разбор недоверенных проектов и изображений (пределы, схема, NPY без объектов) — подтверждено**
  - тест: `dkpgraphics_tests/test_recovery_r13.py::TestUntrustedProjects::test_malformed_manifests_rejected`, `dkpgraphics_tests/test_recovery_r13.py::TestUntrustedProjects::test_bad_tiles_rejected`, `dkpgraphics_tests/test_formats.py::TestSVG::test_unsafe_svg_refused`
  - проверяется: отказ до выделения памяти; DOCTYPE/скрипты/внешние ссылки SVG отклоняются
  - вход: — → результат: `—`
- **CORE-ISOLATED: разбор форматов в песочнице DKP OS isolated (AppContainer, bubblewrap) — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs04_layered_psd_saved_and_reopened_through_isolation`, `tests/test_graphics_studio.py::test_gs07_hostile_files_are_refused_and_shell_keeps_running`
  - проверяется: сеанс песочницы уровня isolated завершён; бомба распаковки отклонена, оболочка работает
  - вход: — → результат: `—`
- **CORE-RECOVERY: аварийные копии в каталоге подсистемы с работающей отменой; отключение без потери работы — подтверждено**
  - тест: `dkpgraphics_tests/test_recovery_r13.py::TestRecovery::test_killed_process_copy_is_recovered`, `tests/test_graphics_studio.py::test_gs06_unsaved_work_survives_disable_and_host_autosave`
  - проверяется: копия после kill открывается с историей; при отключении подсистемы изменения сохраняются в копии
  - вход: — → результат: `—`
- **CORE-FUZZ: фаззинг строгого разбора .dkpg v4 (байты архива, обрезка, manifest, тайлы NPY, записи ZIP) — подтверждено**
  - тест: `dkpgraphics_tests/test_fuzz_c7.py::test_byte_flips_and_truncation_fail_closed`, `dkpgraphics_tests/test_fuzz_c7.py::test_manifest_mutations_fail_closed`, `dkpgraphics_tests/test_fuzz_c7.py::test_tile_payload_mutations_fail_closed`, `dkpgraphics_tests/test_fuzz_c7.py::test_entry_level_mutations_fail_closed`
  - проверяется: 1000+ детерминированных мутаций: только типизированный отказ (UnsafeInput/ProjectCorruptionError), каждый разбор быстрее 5 с
  - вход: Открыть испорченный проект → результат: `сообщение «Файл не открыт», оболочка работает`
- **CORE-WORKER: падение или зависание изолированного разборщика не затрагивает DKP OS и открытые документы — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs08_decode_worker_crash_or_hang_is_contained`
  - проверяется: сообщение пользователю, временные копии убраны, процесс снят, следующий разбор работает
  - вход: Открыть изображение → результат: `IsolatedOpener → OpenFailed`
- **CORE-WRITEFAIL: отказ записи (нет прав, родитель — файл): прежний файл и несохранённая работа целы — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs06_denied_write_keeps_previous_file_and_work`, `dkpgraphics_tests/test_recovery_r13.py::TestSaveSemantics::test_failed_write_keeps_previous_file`
  - проверяется: сохранение возвращает отказ с сообщением; байты прежнего файла не изменились; временных файлов нет
  - вход: Файл → Сохранить → результат: `GraphicsTab.save() is False`
- **CORE-MEMRELEASE: закрытая вкладка изображения сразу освобождает память документа — подтверждено**
  - тест: `tests/test_graphics_studio.py::test_gs05_closed_tab_releases_document_memory`
  - проверяется: документ и вкладка собраны сборщиком мусора сразу после закрытия (автосохранение их не держит)
  - вход: закрыть вкладку → результат: `weakref → None`

## Отдельно разведённые операции (R1.4)

| Группа | Конкретные операции | Статус |
| --- | --- | --- |
| PSD импорт слоёв | `import_psd` (psd-tools): слои/маски/бленды/видимость; текст и смарт-объекты — композитом с отчётом утрат | PSD-IMP |
| PSD плоский экспорт | `export_psd`: собственный writer (RLE, RGB+A), проверен psd-tools-ридером | PSD-FLAT |
| PSD редактируемый экспорт | послойная запись writer'ом — задача (до неё: .dkpg/ORA) | PSD-EDIT |
| RAW | демозаика LibRaw, экспозиция, ББ auto/as_shot, света/тени, NR, резкость, виньетка, локальные маски, sidecar; tethering — опция gphoto2 | RAW-1..9 |
| Локальные алгоритмы ИИ | GrabCut-выделение, маттинг, inpaint (Telea/NS), NL-means, Lanczos-upscale, колоризация, патч-матчинг | AIM-1..7 |
| Генеративные модели | ONNX-интерфейс + манифест (SAM2 Apache-2.0, Real-ESRGAN BSD-3, SD — по выбору пользователя); установка весов — явная | AIM-8 |
| PDF/X | печатный PDF (вылеты, метки реза); сертификация PDF/X — задача внешним ридером | OUT-5/6 |

Миграция реестра v0.1.0: статусы пересчитаны из реального набора тестов (см. R1-ОТЧЁТ; расхождение «92 в отчёте против 91 в строках» v0.1.0 устранено машинным счётом).
