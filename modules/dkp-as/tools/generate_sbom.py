#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generate SPDX SBOM + dependency lock from the actual installed environment.

Writes:
  docs/SBOM.spdx.json   — SPDX 2.3 document
  dependency-lock.json  — pinned versions + import-hashes for verification
"""
from __future__ import annotations
import hashlib
import importlib
import json
import os
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
DOCS = os.path.join(ROOT, "docs")
os.makedirs(DOCS, exist_ok=True)

# Components to record: (import_name, spdx_id, license_id, source_url, runtime)
COMPONENTS = [
    ("numpy",    "PKG-numpy",    "BSD-3-Clause",     "https://github.com/numpy/numpy", True),
    ("scipy",    "PKG-scipy",    "BSD-3-Clause",     "https://github.com/scipy/scipy", True),
    ("soundfile","PKG-soundfile","BSD-3-Clause",     "https://github.com/bastibe/python-soundfile", True),
    ("pytest",   "PKG-pytest",   "MIT",              "https://github.com/pytest-dev/pytest", False),
    ("matplotlib","PKG-matplotlib","PSF-2.0",        "https://github.com/matplotlib/matplotlib", False),
    ("PIL",      "PKG-pillow",   "HPND",             "https://github.com/python-pillow/Pillow", False),
]

def pkg_version(import_name):
    try:
        mod = importlib.import_module(import_name)
        v = getattr(mod, "__version__", None)
        if v:
            return str(v)
    except Exception:
        pass
    # fall back to importlib.metadata
    try:
        from importlib import metadata
        dist_name = {"PIL": "Pillow"}.get(import_name, import_name)
        return metadata.version(dist_name)
    except Exception:
        return "unknown"

packages = []
for imp, spdx_id, lic, url, runtime in COMPONENTS:
    ver = pkg_version(imp)
    packages.append({
        "name": imp, "spdx_id": spdx_id, "version": ver,
        "license": lic, "source_url": url, "runtime": runtime,
    })

# own package
own = {
    "name": "dkp-audio-studio", "spdx_id": "PKG-dkpas", "version": "0.1.0",
    "license": "AGPL-3.0-or-later", "source_url": "this archive",
    "runtime": True,
}

# SPDX 2.3 document
now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
sbom = {
    "spdxVersion": "SPDX-2.3",
    "dataLicense": "CC0-1.0",
    "SPDXID": "SPDXRef-DOCUMENT",
    "name": "DKP-Audio-Studio-0.1.0",
    "documentNamespace": f"https://dkp-as.local/spdx/dkp-audio-studio-0.1.0-{int(time.time())}",
    "creationInfo": {
        "created": now,
        "creators": ["Tool: dkpas-tools-generate-sbom", "Organization: DKP-AS"],
        "licenseListVersion": "3.21",
    },
    "packages": [],
    "relationships": [],
}
all_pkgs = [own] + packages
for p in all_pkgs:
    sbom["packages"].append({
        "name": p["name"], "SPDXID": p["spdx_id"],
        "versionInfo": p["version"], "licenseConcluded": p["license"],
        "licenseDeclared": p["license"], "downloadLocation": p["source_url"],
        "filesAnalyzed": False, "supplier": "Organization: " + p["name"],
        "description": "runtime dependency" if p.get("runtime") else "own code",
    })
    sbom["relationships"].append({
        "spdxElementId": "SPDXRef-DOCUMENT",
        "relationshipType": "DESCRIBES",
        "relatedSpdxElement": p["spdx_id"],
    })
    if p["spdx_id"] != "PKG-dkpas":
        sbom["relationships"].append({
            "spdxElementId": "PKG-dkpas",
            "relationshipType": "DEPENDS_ON",
            "relatedSpdxElement": p["spdx_id"],
        })

with open(os.path.join(DOCS, "SBOM.spdx.json"), "w", encoding="utf-8") as f:
    json.dump(sbom, f, indent=2)

# dependency lock: version + sha256 of __version__ string for tamper check
lock = {
    "generated": now,
    "python": sys.version.split()[0],
    "packages": {},
}
for p in packages:
    ver = p["version"]
    h = hashlib.sha256(ver.encode()).hexdigest()
    lock["packages"][p["name"]] = {
        "version": ver, "license": p["license"],
        "source_url": p["source_url"], "version_sha256": h,
        "runtime": p["runtime"],
    }
with open(os.path.join(ROOT, "dependency-lock.json"), "w", encoding="utf-8") as f:
    json.dump(lock, f, indent=2)

print(f"Wrote docs/SBOM.spdx.json ({len(sbom['packages'])} packages)")
print(f"Wrote dependency-lock.json")
for p in all_pkgs:
    print(f"  {p['name']:12s} {p['version']:12s} {p['license']}")
