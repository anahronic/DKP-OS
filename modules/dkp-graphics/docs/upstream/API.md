# API скриптов/плагинов (dkpgraphics.api.StudioAPI)

Единое ядро для UI, скриптов и CLI: операции идут через EditEngine —
у каждого вызова полный undo.

```python
from dkpgraphics.api import StudioAPI
api = StudioAPI()
api.new(1024, 768, "Постер", dpi=150)
bg = api.add_raster("Фон")
api.fill(bg, (0.1, 0.1, 0.2))                # rgba в [0..1]
api.add_filter(bg, "gaussian_blur", {"radius": 6})
api.add_adjustment("curves", {"points": [(0, 20), (255, 235)]})
api.paint(bg, [{"x": 100, "y": 100, "pressure": 0.8},
               {"x": 220, "y": 140, "pressure": 0.5}],
          {"size": 30, "color": (1, 1, 1, 1), "stabilizer": 0.4})
api.run_action("watermark", {"text": "© DKP", "size": 36})
api.save("poster.dkpg")                      # атомарная запись
api.export_png("poster.png", quality=95)
assert api.undo()
```

Регистр действий (`api.actions()`): resize, auto_levels, exposure,
sharpen, watermark, export_png — одинаковые из UI/CLI/скрипта (тест).

CLI: convert/render/action/batch/info/develop/studio (см. README).
