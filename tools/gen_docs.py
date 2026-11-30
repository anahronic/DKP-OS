"""Генерация документов из реестров кода: docs/FORMAT_REGISTRY.md (реестр форматов).

    python tools/gen_docs.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dkpreadeditor.core.formats import REGISTRY  # noqa: E402


def main():
    out = ROOT / "docs" / "FORMAT_REGISTRY.md"
    out.write_text(REGISTRY.render_markdown(), encoding="utf-8", newline="\n")
    print("записано:", out.relative_to(ROOT))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
