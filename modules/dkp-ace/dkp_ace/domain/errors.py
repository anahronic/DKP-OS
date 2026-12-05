# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Доменные ошибки DKP-ACE: машинные коды, сообщения без секретов.

Коды соответствуют соглашению контрактов (ContractError-подобные
машинные коды); текст — для человека, без токенов, путей секретов
и содержимого личных данных (ACE-R03/R13).
"""
from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    # общие
    INVALID_SCHEMA = "invalid_schema"
    NOT_FOUND = "not_found"
    INVALID_STATE = "invalid_state"
    CANCELLED = "cancelled"
    BUDGET_EXCEEDED = "budget_exceeded"
    # политика и права (ACE-R12)
    POLICY_DENIED = "policy_denied"
    UNKNOWN_PERMISSION = "unknown_permission"
    # инференс (ACE-R04)
    INFERENCE_UNAVAILABLE = "inference_unavailable"
    MODEL_NOT_FOUND = "model_not_found"
    MODEL_INVALID = "model_invalid"
    CONTEXT_OVERFLOW = "context_overflow"
    # сеть (ACE-R13)
    NETWORK_DISABLED = "network_disabled"
    # память (ACE-R07)
    MEMORY_SCOPE_DENIED = "memory_scope_denied"
    CONSENT_REQUIRED = "consent_required"
    # навыки (ACE-R10)
    SKILL_QUARANTINED = "skill_quarantined"
    SKILL_INVALID_PACKAGE = "skill_invalid_package"
    DEPENDENCY_UNMET = "dependency_unmet"
    # лаборатория (ACE-R11)
    LAB_UNAVAILABLE = "lab_unavailable"
    LAB_SANDBOX_REQUIRED = "lab_sandbox_required"
    # хранение/восстановление (ACE-R16)
    BACKUP_CORRUPT = "backup_corrupt"
    MIGRATION_FAILED = "migration_failed"


class Error(Exception):
    """Доменная ошибка: код машины + сообщение человека (без секретов)."""

    def __init__(self, code: ErrorCode | str, message: str,
                 details: dict | None = None):
        self.code = ErrorCode(code)
        self.message = message
        self.details = details or {}
        super().__init__(f"[{self.code.value}] {message}")
