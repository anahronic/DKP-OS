# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ошибки с машинным кодом, локализуемым сообщением и безопасным восстановлением (ТЗ §2).

Каждая ошибка несёт:
* ``code`` — стабильный машинный код (контракт v1, не меняется);
* ``message`` — текст для человека (локализуется на уровне UI через i18n);
* ``recovery`` — рекомендованное безопасное действие (idempotent_retry,
  user_action, fatal и т.п.), никогда не выполняемое автоматически.
"""
from __future__ import annotations

from enum import Enum


class Recovery(str, Enum):
    """Категория безопасного восстановления. Система сама не «чинит» состояние."""
    IDEMPOTENT_RETRY = "idempotent_retry"   # повтор безопасен (идемпотентно)
    USER_ACTION = "user_action"             # нужно явное действие пользователя
    RESTART_COMPONENT = "restart_component"  # перезапустить компонент (напр. Hub)
    FATAL = "fatal"                          # восстановление вне приложения
    NONE = "none"


class DomainErrorCode(str, Enum):
    """Машинные коды ошибок домена. Стабильный контракт v1."""
    # Валидация данных
    INVALID_SCHEMA = "invalid_schema"
    INVALID_STATE = "invalid_state"
    # Жизненный цикл
    INVALID_TRANSITION = "invalid_transition"
    FORBIDDEN_TRANSITION = "forbidden_transition"
    EVIDENCE_REQUIRED = "evidence_required"
    EVIDENCE_STALE = "evidence_stale"
    EXTERNAL_EVIDENCE_REQUIRED = "external_evidence_required"
    SELF_REVIEW_FORBIDDEN = "self_review_forbidden"
    SECOND_REVIEW_REQUIRED = "second_review_required"
    # Согласия
    CONSENT_REQUIRED = "consent_required"
    CONSENT_EXPIRED = "consent_expired"
    CONSENT_REVOKED = "consent_revoked"
    # Полномочия (Policy Gate)
    POLICY_DENIED = "policy_denied"
    POLICY_UNAVAILABLE = "policy_unavailable"     # fail-closed: аудит/политика недоступны
    AUDIT_UNAVAILABLE = "audit_unavailable"
    # Хранилище
    STORAGE_CONFLICT = "storage_conflict"         # оптимистическая блокировка
    STORAGE_FAILED = "storage_failed"
    MIGRATION_FAILED = "migration_failed"
    NOT_FOUND = "not_found"
    DUPLICATE = "duplicate"
    # Инфраструктура
    GIT_FAILED = "git_failed"
    SANDBOX_UNAVAILABLE = "sandbox_unavailable"
    SANDBOX_TIMEOUT = "sandbox_timeout"
    SANDBOX_ESCAPE_DETECTED = "sandbox_escape_detected"
    ACE_UNAVAILABLE = "ace_unavailable"
    ACE_BUDGET_EXCEEDED = "ace_budget_exceeded"
    HUB_UNAVAILABLE = "hub_unavailable"
    HUB_CONFLICT = "hub_conflict"
    HUB_RATE_LIMITED = "hub_rate_limited"
    NETWORK_DISABLED = "network_disabled"        # сеть выключена политикой/настройкой
    # Безопасность
    INVALID_SIGNATURE = "invalid_signature"
    MALICIOUS_ARCHIVE = "malicious_archive"
    PATH_ESCAPE = "path_escape"
    SUSPICIOUS_CONTENT = "suspicious_content"
    # Отмена и ресурсы
    CANCELLED = "cancelled"
    BUDGET_EXCEEDED = "budget_exceeded"
    DISK_FULL = "disk_full"
    TIMEOUT = "timeout"
    # Прочее
    INTERNAL = "internal"


# Категория восстановления по коду (детерминированное отображение).
_RECOVERY: dict[DomainErrorCode, Recovery] = {
    DomainErrorCode.INVALID_SCHEMA: Recovery.USER_ACTION,
    DomainErrorCode.INVALID_STATE: Recovery.USER_ACTION,
    DomainErrorCode.INVALID_TRANSITION: Recovery.USER_ACTION,
    DomainErrorCode.FORBIDDEN_TRANSITION: Recovery.USER_ACTION,
    DomainErrorCode.EVIDENCE_REQUIRED: Recovery.USER_ACTION,
    DomainErrorCode.EVIDENCE_STALE: Recovery.USER_ACTION,
    DomainErrorCode.EXTERNAL_EVIDENCE_REQUIRED: Recovery.USER_ACTION,
    DomainErrorCode.SELF_REVIEW_FORBIDDEN: Recovery.USER_ACTION,
    DomainErrorCode.SECOND_REVIEW_REQUIRED: Recovery.USER_ACTION,
    DomainErrorCode.CONSENT_REQUIRED: Recovery.USER_ACTION,
    DomainErrorCode.CONSENT_EXPIRED: Recovery.USER_ACTION,
    DomainErrorCode.CONSENT_REVOKED: Recovery.USER_ACTION,
    DomainErrorCode.POLICY_DENIED: Recovery.USER_ACTION,
    DomainErrorCode.POLICY_UNAVAILABLE: Recovery.RESTART_COMPONENT,
    DomainErrorCode.AUDIT_UNAVAILABLE: Recovery.RESTART_COMPONENT,
    DomainErrorCode.STORAGE_CONFLICT: Recovery.USER_ACTION,
    DomainErrorCode.STORAGE_FAILED: Recovery.IDEMPOTENT_RETRY,
    DomainErrorCode.MIGRATION_FAILED: Recovery.FATAL,
    DomainErrorCode.NOT_FOUND: Recovery.USER_ACTION,
    DomainErrorCode.DUPLICATE: Recovery.USER_ACTION,
    DomainErrorCode.GIT_FAILED: Recovery.USER_ACTION,
    DomainErrorCode.SANDBOX_UNAVAILABLE: Recovery.USER_ACTION,
    DomainErrorCode.SANDBOX_TIMEOUT: Recovery.IDEMPOTENT_RETRY,
    DomainErrorCode.SANDBOX_ESCAPE_DETECTED: Recovery.FATAL,
    DomainErrorCode.ACE_UNAVAILABLE: Recovery.USER_ACTION,
    DomainErrorCode.ACE_BUDGET_EXCEEDED: Recovery.USER_ACTION,
    DomainErrorCode.HUB_UNAVAILABLE: Recovery.IDEMPOTENT_RETRY,
    DomainErrorCode.HUB_CONFLICT: Recovery.USER_ACTION,
    DomainErrorCode.HUB_RATE_LIMITED: Recovery.IDEMPOTENT_RETRY,
    DomainErrorCode.NETWORK_DISABLED: Recovery.USER_ACTION,
    DomainErrorCode.INVALID_SIGNATURE: Recovery.USER_ACTION,
    DomainErrorCode.MALICIOUS_ARCHIVE: Recovery.USER_ACTION,
    DomainErrorCode.PATH_ESCAPE: Recovery.FATAL,
    DomainErrorCode.SUSPICIOUS_CONTENT: Recovery.USER_ACTION,
    DomainErrorCode.CANCELLED: Recovery.NONE,
    DomainErrorCode.BUDGET_EXCEEDED: Recovery.USER_ACTION,
    DomainErrorCode.DISK_FULL: Recovery.FATAL,
    DomainErrorCode.TIMEOUT: Recovery.IDEMPOTENT_RETRY,
    DomainErrorCode.INTERNAL: Recovery.FATAL,
}


class Error(Exception):
    """Доменная ошибка: машинный код + сообщение + безопасное восстановление.

    Обычный класс (не frozen dataclass): исключению Python присваивает
    ``__traceback__``, что запрещено frozen-датаclass-ами.
    """

    def __init__(self, code: DomainErrorCode, message: str,
                 details: dict | None = None):
        if not isinstance(code, DomainErrorCode):
            raise TypeError(f"code должен быть DomainErrorCode, получен {code!r}")
        super().__init__(f"[{code.value}] {message}")
        self.code = code
        self.message = message
        self.details = details or {}

    def __str__(self) -> str:
        return f"[{self.code.value}] {self.message}"

    @property
    def recovery(self) -> Recovery:
        return _RECOVERY.get(self.code, Recovery.NONE)

    def to_dict(self) -> dict:
        """Машинное представление для API/UI (версионированный DTO)."""
        return {
            "code": self.code.value,
            "message": self.message,
            "recovery": self.recovery.value,
            "details": self.details or {},
        }
