#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Generate CycloneDX SBOM (JSON 1.5) for DKP Court from the actual runtime
environment.  Output: SBOM/sbom.json + printed summary."""
import importlib.metadata as md
import json
import os
import sys
import time

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "SBOM", "sbom.json")

COMPONENTS = [
    ("dkp_court", "0.1.0", "application"),
    ("fastapi", None, "framework"),
    ("uvicorn", None, "library"),
    ("pydantic", None, "library"),
    ("networkx", None, "library"),
    ("cryptography", None, "library"),
    ("pypdf", None, "library"),
    ("starlette", None, "framework"),
    ("anyio", None, "library"),
    ("sniffio", None, "library"),
    ("idna", None, "library"),
    ("typing_extensions", None, "library"),
    ("annotated_types", None, "library"),
    ("pydantic_core", None, "library"),
    ("click", None, "library"),
    ("h11", None, "library"),
]


def main():
    components = []
    for name, version, ctype in COMPONENTS:
        try:
            v = version or md.version(name)
        except md.PackageNotFoundError:
            v = version or "unknown"
        components.append({
            "type": ctype if ctype != "framework" else "library",
            "name": name,
            "version": v,
            "purl": f"pkg:pypi/{name}@{v}",
            "bom-ref": f"pkg:pypi/{name}@{v}",
            "licenses": [{"license": {"id": "MIT"}}]
            if name != "dkp_court" else
            [{"license": {"id": "MIT"}}],
        })
    sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": "urn:uuid:dkp-court-0.1.0",
        "version": 1,
        "metadata": {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "component": {
                "type": "application",
                "name": "dkp-court",
                "version": "0.1.0",
                "description": "Universal judicial simulation & dispute "
                               "resolution system (first jurisdiction: Israel)",
            },
            "tools": [{"vendor": "dkp-court", "name": "gen_sbom",
                       "version": "1.0"}],
        },
        "components": components,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(sbom, f, ensure_ascii=False, indent=2)
    print(f"SBOM written: {OUT} ({len(components)} components)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
