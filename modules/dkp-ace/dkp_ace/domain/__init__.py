# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Домен DKP-ACE: модели, ошибки, события (без Qt, без adapters)."""
from .errors import Error, ErrorCode
from .events import DomainEvent, EventBus
from .model import (AdapterRecord, DatasetRecord, JobRecord, JobStatus,
                    JobType, LabReport, MemoryKind, MemoryRecord, ModelInfo,
                    SkillRecord, SkillState, SleepEntry, SleepPhase,
                    Verification, canonical_json, new_id, sha256_hex, to_iso,
                    utc_now)

__all__ = [
    "Error", "ErrorCode", "DomainEvent", "EventBus",
    "AdapterRecord", "DatasetRecord", "JobRecord", "JobStatus", "JobType",
    "LabReport", "MemoryKind", "MemoryRecord", "ModelInfo", "SkillRecord",
    "SkillState", "SleepEntry", "SleepPhase", "Verification",
    "canonical_json", "new_id", "sha256_hex", "to_iso", "utc_now",
]
