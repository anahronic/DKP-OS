# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.cli — headless CLI (AUT: те же действия, что из UI).

    python -m dkpgraphics convert in.png out.webp
    python -m dkpgraphics render proj.dkpg out.png
    python -m dkpgraphics action <имя> in.dkpg out.png --params '{"stops":0.5}'
    python -m dkpgraphics batch queue.json
    python -m dkpgraphics info file.png
"""
from __future__ import annotations

import argparse
import json
import sys


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="dkpgraphics")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("convert")
    c.add_argument("input")
    c.add_argument("output")
    c.add_argument("--quality", type=int, default=92)

    c = sub.add_parser("render")
    c.add_argument("project")
    c.add_argument("output")

    c = sub.add_parser("action")
    c.add_argument("name")
    c.add_argument("input")
    c.add_argument("output")
    c.add_argument("--params", default="{}")

    c = sub.add_parser("batch")
    c.add_argument("queue")

    c = sub.add_parser("info")
    c.add_argument("path")

    c = sub.add_parser("develop")
    c.add_argument("raw")
    c.add_argument("output")
    c.add_argument("--exposure", type=float, default=0.0)

    c = sub.add_parser("studio", help="запустить графический интерфейс")

    args = p.parse_args(argv)

    if args.cmd == "convert":
        from .io.raster import open_image, save_image
        save_image(open_image(args.input), args.output,
                   quality=args.quality)
        print(f"ok {args.output}")
        return 0

    if args.cmd == "render":
        from .io.native import load_document
        from .io.raster import save_image
        from .core.compositor import render_u8
        doc = load_document(args.project)
        save_image(render_u8(doc), args.output)
        print(f"ok {args.output}")
        return 0

    if args.cmd == "action":
        from .core import automation
        from .io.native import load_document
        from .io.raster import save_image
        from .core.compositor import render_u8
        doc = load_document(args.input)
        automation.run_action(doc, None, args.name,
                               json.loads(args.params))
        save_image(render_u8(doc), args.output)
        print(f"ok {args.name} -> {args.output}")
        return 0

    if args.cmd == "batch":
        from .core.automation import BatchQueue
        q = json.load(open(args.queue, encoding="utf-8"))
        queue = BatchQueue(q.get("name", "cli-batch"))
        for t in q.get("tasks", []):
            from .core.automation import BatchTask
            queue.tasks.append(BatchTask(t["kind"], t.get("params", {})))
        if q.get("dry_run"):
            for line in queue.dry_run():
                print(line)
            return 0
        rep = queue.run()
        print(json.dumps({k: v for k, v in rep.items() if k != "results"},
                         ensure_ascii=False))
        return 0

    if args.cmd == "info":
        from PIL import Image
        img = Image.open(args.path)
        print(json.dumps({"path": args.path, "format": img.format,
                          "size": img.size, "mode": img.mode,
                          "info_keys": sorted((img.info or {}).keys())},
                         ensure_ascii=False))
        return 0

    if args.cmd == "develop":
        from .core.rawproc import RawDevelopParams, develop_raw
        from .io.raster import save_image
        p = RawDevelopParams(exposure_stops=args.exposure)
        save_image(develop_raw(args.raw, p), args.output)
        print(f"ok {args.output}")
        return 0

    if args.cmd == "studio":
        from .studio.app import run_standalone
        return run_standalone(sys.argv[:1])

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
