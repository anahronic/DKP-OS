# Спецификация нативного формата .dkpg (v3)

## Контейнер
ZIP (deflate). Обязательные элементы: `manifest.json`, `mimetype`
(«image/dkp-graphics»). Каталоги: `layers/`, `data/` (linked),
`Thumbnails/`.

## manifest.json
```json
{
  "format": "dkpg", "version": 3,
  "created_at": 1796000000.0, "saved_at": 1796000100.0,
  "name": "Афиша",
  "canvas": {"width": 800, "height": 500, "dpi": 300.0,
              "profile": "sRGB", "linear_blend": false},
  "layers": [ {метаданные слоя…} ],
  "guides": [], "notes": [],
  "animation": {"fps": 12, "frame_count": 1, "onion_skin": true,
                 "exposure": {"1": 3}, "markers": {}, "loop": {}},
  "history_journal_len": 42
}
```

## Слой
`layers/NNNN-<layer_id>.npy` — пиксели float32 RGBA (H,W,4), диапазон
[0,1], straight alpha, точность без потерь (np.save, allow_pickle=False).
`layers/NNNN-<id>.mask.png` — растровая маска, 8-битный L.
`layers/NNNN-<id>.payload.json` — векторные пути (узлы/ручки/обводки/
градиенты) или текстовый payload (текст/шрифт/размер/цвет/выравнивание/
направление). Манифест слоя: kind (raster|vector|text|group|group_end|
adjustment), visible, opacity, fill_opacity, blend, clip_to_below, locked,
offset_x/y, filter_stack [{op, params, enabled, mask?}], anim {кадры:
{visible, offset_x, offset_y, opacity}}, linked_path, instance_of, tags.

## Устойчивость
- Атомарность: запись во временный файл + rename; временные файлы не
  остаются (тест).
- Восстановление: `.dkpg-recovery/<имя>.autosave.dkpg` (Автосейв);
  повреждённый ZIP → диагностика ProjectCorruptionError.
- Композит-резерв: `composite.png` (8-битный рендер) для восстановления
  содержимого сторонними читателями.
- Миграции: v1→v3 (кадры анимации по умолчанию) — применяются при
  открытии, покрытие тестами.
