# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reproduce DKP-QA-001 iteration-1 findings against a given code tree (only synthetic files).
    python repro.py <code root>   → JSON with one verdict per finding
"""
import json
import math
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, sys.argv[1])
out = {}

# QA-001-001: planted link at the predictable temp name
from dkpreadeditor.core.project import MANIFEST_NAME, Project  # noqa: E402

for variant in ("hardlink", "symlink"):
    d = Path(tempfile.mkdtemp(prefix="qa1-"))
    victim = d / "foreign-document.txt"
    victim.write_text("FOREIGN DOCUMENT", encoding="utf-8")
    planted = d / (MANIFEST_NAME + ".~tmp")
    try:
        (os.link if variant == "hardlink" else os.symlink)(victim, planted)
    except OSError as e:
        out[f"QA-001-001/{variant}"] = f"not reproducible here: {e.__class__.__name__}: {e}"
        continue
    err = None
    try:
        Project(d, "Test").save()
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    content = victim.read_text(encoding="utf-8")
    manifest = d / MANIFEST_NAME
    out[f"QA-001-001/{variant}"] = {
        "foreign_file_overwritten": content != "FOREIGN DOCUMENT",
        "manifest_is_symlink": manifest.is_symlink(),
        "manifest_shares_inode_with_foreign_file": manifest.exists() and os.path.samefile(manifest, victim),
        "error": err}

# QA-001-002: agent caller without permissions
from dkpreadeditor.core.commands import Caller, Command, CommandError, CommandRegistry  # noqa: E402

reg = CommandRegistry()
reg.register(Command("file.write", "write", lambda ctx, params: "executed", permissions={"write"}))
try:
    out["QA-001-002"] = {"result": reg.execute("file.write", caller=Caller("agent", "test"))}
except CommandError as e:
    out["QA-001-002"] = {"denied": e.code}

# QA-001-003: integrity removed, name changed
from dkpreadeditor.core.project import ProjectError  # noqa: E402

d = Path(tempfile.mkdtemp(prefix="qa3-"))
path = Project(d, "Original").save()
m = json.loads(path.read_text(encoding="utf-8"))
del m["integrity"]
m["name"] = "Tampered"
try:
    out["QA-001-003"] = {"loaded_name": Project.from_dict(m, d, verify_integrity=True).name}
except ProjectError as e:
    out["QA-001-003"] = {"rejected": str(e)}

# QA-001-004: NaN with minimum/maximum
from dkpreadeditor.core.schema import SchemaError, validate  # noqa: E402

try:
    v = validate({"v": math.nan}, {"type": "object", "properties": {"v": {"type": "number", "minimum": 0,
                                                                          "maximum": 1}}})
    out["QA-001-004"] = {"accepted": repr(v)}
except SchemaError as e:
    out["QA-001-004"] = {"rejected": str(e)}

# QA-001-005: shared mutable default
schema = {"type": "object", "properties": {"x": {"type": "array", "default": []}}}
first = validate({}, schema)
first["x"].append("changed")
out["QA-001-005"] = {"second_call": validate({}, schema)}

print(json.dumps(out, ensure_ascii=False, indent=1))
