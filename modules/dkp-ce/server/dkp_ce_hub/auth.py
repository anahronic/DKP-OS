# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Аутентификация Hub (ТЗ §7).

Документированная стандартная схема:
* **локальная dev-идентичность** (username + scrypt-пароль + JWT HS256) —
  ТОЛЬКО для разработки/demo; в production сервер отказывается стартовать,
  пока не настроен OIDC (production guard);
* **OIDC** (production): validating issuer/audience — конфигурация через
  переменные окружения; реальный провайдер подставляет владелец.

Токены: короткоживущий access-JWT (30 мин); в логи токены не пишутся;
refresh-токены не хранятся (повторный логин). Пароли — scrypt из stdlib.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .db import User, session_scope

JWT_ISSUER = "dkp-ce-hub"
JWT_TTL_SECONDS = 1800
_BEARER = HTTPBearer(auto_error=False)


class ProductionGuardError(RuntimeError):
    pass


def check_production_guard() -> None:
    """Production guard: локальная идентичность запрещена в production."""
    env = os.environ.get("DKP_CE_HUB_ENV", "development")
    if env == "production":
        oidc_issuer = os.environ.get("DKP_CE_HUB_OIDC_ISSUER", "")
        if not oidc_issuer:
            raise ProductionGuardError(
                "DKP_CE_HUB_ENV=production требует OIDC "
                "(DKP_CE_HUB_OIDC_ISSUER/AUDIENCE); локальная парольная "
                "идентичность разрешена только в development/demo")


def hash_password(password: str) -> str:
    """scrypt-хеш пароля (соль+params внутри строки)."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + \
        base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, digest_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)
        return hmac.compare_digest(digest, expected)
    except (ValueError, TypeError):
        return False


def _jwt_secret() -> str:
    """Секрет подписи JWT: явная переменная окружения.

    В development при отсутствии переменной — детерминированный
    демонстрационный секрет (печатается предупреждение при старте сервера);
    production требует DKP_CE_HUB_JWT_SECRET.
    """
    secret = os.environ.get("DKP_CE_HUB_JWT_SECRET", "")
    if secret:
        return secret
    env = os.environ.get("DKP_CE_HUB_ENV", "development")
    if env == "production":
        raise ProductionGuardError("DKP_CE_HUB_JWT_SECRET обязателен в production")
    return "dev-demo-secret-do-not-use-in-production"


def make_jwt(user_id: str, username: str, roles: list[str],
             ttl: int = JWT_TTL_SECONDS) -> str:
    import jwt as pyjwt
    now = int(time.time())
    payload = {
        "sub": user_id, "username": username, "roles": roles,
        "iss": JWT_ISSUER, "iat": now, "exp": now + ttl,
        "jti": secrets.token_hex(8),
    }
    return pyjwt.encode(payload, _jwt_secret(), algorithm="HS256")


def decode_jwt(token: str) -> dict:
    import jwt as pyjwt
    try:
        return pyjwt.decode(token, _jwt_secret(), algorithms=["HS256"],
                            issuer=JWT_ISSUER)
    except pyjwt.ExpiredSignatureError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                            "Токен истёк") from exc
    except pyjwt.InvalidTokenError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                            "Некорректный токен") from exc


def current_user(request: Request,
                 credentials: Optional[HTTPAuthorizationCredentials] = Depends(_BEARER)
                 ) -> User:
    """Текущий пользователь по JWT; запись в request.state для аудита."""
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Требуется Bearer-токен")
    payload = decode_jwt(credentials.credentials)
    with session_scope(request.app.state.session_factory) as session:
        user = session.get(User, payload["sub"])
        if user is None or not user.active or user.deleted_at is not None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Пользователь неактивен")
        request.state.actor = f"hub_user:{user.username}"
        return user


def optional_user(request: Request) -> Optional[User]:
    """Опциональная аутентификация: валидный токен -> пользователь, иначе None.

    Анонимный доступ (None) разрешается на уровне эндпоинта флагом оператора
    ``allow_anonymous_read``; аутентифицированный доступ работает всегда.
    """
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        try:
            payload = decode_jwt(auth[7:])
            with session_scope(request.app.state.session_factory) as session:
                user = session.get(User, payload["sub"])
                if user is not None and user.active and user.deleted_at is None:
                    request.state.actor = f"hub_user:{user.username}"
                    return user
        except HTTPException:
            pass
    return None


def require_roles(user: User, roles: tuple[str, ...]) -> User:
    needed = set(roles)
    if not needed & set(user.roles or []):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            f"Требуется одна из ролей: {', '.join(sorted(needed))}")
    return user
