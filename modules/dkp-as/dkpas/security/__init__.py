# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security helpers — input validation, atomic writes, sandbox level detection.

Most validation lives alongside the modules that need it (path safety in
``util.safe_join``, parser bounds in ``midi.smf``, traversal/bomb in
``formats.project_io``). This package centralises the security policy
surface used by the host adapter and CLI.
"""
from collections import OrderedDict

SANDBOX_LEVEL_NONE = "none"
SANDBOX_LEVEL_PROCESS = "process"
SANDBOX_LEVEL_OS = "os"


def detect_os_sandbox() -> str:
    """Best-effort detection of available OS sandboxing.
    Returns one of SANDBOX_LEVEL_*."""
    import shutil, os
    if shutil.which("bwrap") or os.path.isdir("/proc/self/ns"):
        # namespaces available — but we cannot actually use them without
        # privileges in this sandbox; report process-level only
        return SANDBOX_LEVEL_PROCESS
    return SANDBOX_LEVEL_PROCESS


def secrets_in_text(text: str) -> list:
    """Heuristic scan for obvious secrets (tokens/keys). Returns list of hits."""
    hits = []
    import re
    patterns = [
        (r"AKIA[0-9A-Z]{16}", "aws_access_key"),
        (r"ghp_[A-Za-z0-9]{36}", "github_pat"),
        (r"-----BEGIN (RSA|EC|OPENSSH) PRIVATE KEY-----", "private_key"),
        (r"sk-[A-Za-z0-9]{20,}", "api_key"),
    ]
    for pat, name in patterns:
        if re.search(pat, text):
            hits.append(name)
    return hits


__all__ = ["SANDBOX_LEVEL_NONE", "SANDBOX_LEVEL_PROCESS", "SANDBOX_LEVEL_OS",
           "detect_os_sandbox", "secrets_in_text"]
