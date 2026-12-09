# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Подпись пакетов — служба ``signing`` 1.0 (S-25 §9 общесистемные механизмы, §10 сценарий C; D-083).

Одна проверка подписи для всех подсистем: пакет навыка DKP-ACE, пакет-кандидат DKP-CE и любой другой
ZIP-пакет, который модуль принимает извне. Подсистема **не решает сама**, подписан ли пакет: статус
вычисляет DKP OS по ключам, которым доверяет пользователь.

* Подпись — Ed25519 (``cryptography``) в записи ``signature.json`` внутри ZIP. Подписывается не архив
  целиком, а канонический список ``[имя, SHA-256 содержимого]`` всех остальных записей, вместе с
  форматом, **областью** (``scope``: например ``dkp-ace.skill``), идентификатором ключа и именем
  издателя. Добавить, убрать, переименовать или изменить запись, перенести подпись в пакет другой
  области или подменить имя издателя — значит получить ``invalid``.
* Статус, который пакет объявляет о себе сам (``"signature": {"status": "verified"}`` в манифесте),
  ничего не значит: проверку делает только ``verify_bytes``/``verify_package``.
* Доверие — ``TrustStore``: открытые ключи издателей, которые **пользователь** добавил явно, с
  областями, для которых ключ принимается. Модули список только читают (``ScopedSigning.trusted``);
  добавление и удаление — действия пользователя в оболочке, с записью в аудит. Повреждённый файл
  доверия — нет доверенных ключей (отказ в сторону безопасности), а не «доверять всем».
* Итог проверки: ``verified`` — подпись верна и ключ доверен для этой области; ``untrusted_key`` —
  ключ неизвестен или не доверен для области (подпись в этом случае не проверяется и ничего не
  доказывает); ``invalid`` — подпись не сходится, другая область, повреждённый архив или запись
  подписи; ``unsigned`` — записи подписи нет.
* Подписывает модуль своим ключом (``ScopedSigning.sign_bytes``) только при одобренном праве
  ``signing.sign`` (проверяется при каждом вызове: отзыв действует сразу). Закрытый ключ хранится в
  Secret Store DKP OS в пространстве модуля и наружу не выдаётся.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import threading
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .api import ContractError

CONTRACT_VERSION = "1.0"
FORMAT = "dkp-package-signature/1"
SIGNATURE_ENTRY = "signature.json"
MAX_PACKAGE_BYTES = 64 * 1024 * 1024
MAX_UNPACKED_BYTES = 256 * 1024 * 1024
MAX_ENTRIES = 1024
MAX_SIGNATURE_BYTES = 16 * 1024
SCOPE = re.compile(r"^[a-z][a-z0-9_-]{0,31}(\.[a-z][a-z0-9_-]{0,31}){1,3}$")
KEY_ID = re.compile(r"^[0-9a-f]{16}$")
PUBLISHER_MAX = 120
STATUSES = ("verified", "untrusted_key", "invalid", "unsigned")
SECRET_NAME = "signing.ed25519"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text, size: int) -> bytes:
    try:
        raw = base64.b64decode(str(text), validate=True)
    except (ValueError, TypeError):
        raise ContractError("invalid_params", "ключ или подпись не в base64") from None
    if len(raw) != size:
        raise ContractError("invalid_params", f"ожидалось {size} байт, получено {len(raw)}")
    return raw


def key_id_of(public_raw: bytes) -> str:
    """Идентификатор ключа — первые 16 знаков SHA-256 открытого ключа (32 байта Ed25519)."""
    return hashlib.sha256(public_raw).hexdigest()[:16]


def fingerprint(public_raw: bytes) -> str:
    """Отпечаток для сверки с издателем по независимому каналу: SHA-256 открытого ключа группами."""
    h = hashlib.sha256(public_raw).hexdigest()
    return " ".join(h[i:i + 4] for i in range(0, 32, 4))


def _check_scope(scope: str) -> str:
    if not isinstance(scope, str) or not SCOPE.match(scope):
        raise ContractError("invalid_params", f"область подписи — «модуль.вид»: {scope!r}")
    return scope


def _check_publisher(publisher) -> str:
    if not isinstance(publisher, str) or len(publisher) > PUBLISHER_MAX or any(ord(c) < 32 for c in publisher):
        raise ContractError("invalid_params", f"имя издателя — строка до {PUBLISHER_MAX} знаков")
    return publisher.strip()


# ---------------------------------------------------------------------- содержимое пакета

def _read_entries(data: bytes) -> tuple[list[zipfile.ZipInfo], dict[str, bytes]]:
    """Записи архива и их содержимое; отказ при путях за пределы, дублях и превышении объёма."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ContractError("invalid_params", "пакет — непустые байты")
    if len(data) > MAX_PACKAGE_BYTES:
        raise ContractError("invalid_params", f"пакет больше {MAX_PACKAGE_BYTES} байт")
    try:
        zf = zipfile.ZipFile(io.BytesIO(bytes(data)))
    except (zipfile.BadZipFile, ValueError):
        raise ContractError("invalid_params", "пакет не является ZIP-архивом") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ContractError("invalid_params", f"в пакете больше {MAX_ENTRIES} записей")
        names = [i.filename for i in infos]
        if len(set(names)) != len(names):
            raise ContractError("invalid_params", "в пакете повторяются имена записей")
        contents, total = {}, 0
        for info in infos:
            name = info.filename
            if (not name or name.startswith("/") or "\\" in name or ":" in name
                    or ".." in name.split("/")):
                raise ContractError("invalid_params", f"недопустимое имя записи: {name!r}")
            left = MAX_UNPACKED_BYTES - total
            try:
                with zf.open(info) as f:
                    body = f.read(left + 1)        # объявленный размер не доверяется
            except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, EOFError):
                raise ContractError("invalid_params", f"запись {name!r} не читается") from None
            total += len(body)
            if total > MAX_UNPACKED_BYTES:
                raise ContractError("invalid_params", "распакованный объём пакета слишком велик")
            contents[name] = body
    return infos, contents


def _message(scope: str, key_id: str, publisher: str, contents: dict[str, bytes]) -> bytes:
    entries = sorted([name, hashlib.sha256(body).hexdigest()]
                     for name, body in contents.items() if name != SIGNATURE_ENTRY)
    doc = {"format": FORMAT, "scope": scope, "key_id": key_id, "publisher": publisher, "entries": entries}
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class SignatureCheck:
    status: str                 # verified | untrusted_key | invalid | unsigned
    scope: str = ""
    key_id: str = ""
    publisher: str = ""         # для untrusted_key/invalid — имя, которое пакет заявляет сам (не проверено)
    reason: str = ""
    package_sha256: str = ""
    checked_at: str = ""

    @property
    def verified(self) -> bool:
        return self.status == "verified"

    def to_dict(self) -> dict:
        return asdict(self)


def read_signature(data: bytes) -> dict | None:
    """Запись подписи пакета как есть (для показа пользователю перед решением о доверии) или ``None``."""
    _infos, contents = _read_entries(data)
    raw = contents.get(SIGNATURE_ENTRY)
    if raw is None:
        return None
    if len(raw) > MAX_SIGNATURE_BYTES:
        raise ContractError("invalid_params", "запись подписи слишком велика")
    try:
        sig = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ContractError("invalid_params", "запись подписи не читается") from None
    if not isinstance(sig, dict) or sig.get("format") != FORMAT:
        raise ContractError("invalid_params", "неизвестный формат записи подписи")
    for key in ("scope", "key_id", "publisher", "public_key", "sig"):
        if not isinstance(sig.get(key), str):
            raise ContractError("invalid_params", f"в записи подписи нет поля {key}")
    if not KEY_ID.match(sig["key_id"]):
        raise ContractError("invalid_params", "недопустимый идентификатор ключа")
    return sig


def verify_bytes(data: bytes, trust: "TrustStore", scope: str) -> SignatureCheck:
    """Проверка подписи пакета для области ``scope`` по ключам, которым доверяет пользователь."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    _check_scope(scope)
    stamp = {"scope": scope, "checked_at": _now(),
             "package_sha256": hashlib.sha256(bytes(data)).hexdigest() if isinstance(data, (bytes, bytearray))
             else ""}
    try:
        _infos, contents = _read_entries(data)
        if SIGNATURE_ENTRY not in contents:
            return SignatureCheck("unsigned", reason="в пакете нет записи подписи", **stamp)
        sig = read_signature(data)
    except ContractError as e:
        return SignatureCheck("invalid", reason=e.message, **stamp)
    claimed = {"key_id": sig["key_id"], "publisher": sig["publisher"][:PUBLISHER_MAX]}
    if sig["scope"] != scope:
        return SignatureCheck("invalid", reason=f"пакет подписан для области {sig['scope'][:64]!r}", **claimed,
                              **stamp)
    entry = trust.get(sig["key_id"])
    if entry is None:
        return SignatureCheck("untrusted_key", reason="ключ издателя не входит в список доверенных", **claimed,
                              **stamp)
    if not trust.allows(sig["key_id"], scope):
        return SignatureCheck("untrusted_key", reason=f"ключ не доверен для области {scope}", **claimed, **stamp)
    try:
        public = Ed25519PublicKey.from_public_bytes(_unb64(entry["public_key"], 32))
        public.verify(_unb64(sig["sig"], 64), _message(scope, sig["key_id"], sig["publisher"], contents))
    except (ContractError, InvalidSignature, ValueError):
        return SignatureCheck("invalid", reason="подпись не соответствует содержимому пакета", **claimed, **stamp)
    return SignatureCheck("verified", key_id=sig["key_id"], publisher=entry["publisher"], **stamp)


def generate_private_key() -> bytes:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
    return Ed25519PrivateKey.generate().private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())


def public_key_of(private_raw: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    return Ed25519PrivateKey.from_private_bytes(private_raw).public_key().public_bytes(Encoding.Raw,
                                                                                         PublicFormat.Raw)


def sign_bytes(data: bytes, private_raw: bytes, publisher: str, scope: str) -> bytes:
    """Подписанная копия пакета: прежняя запись подписи заменяется, остальные записи переносятся как есть."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    _check_scope(scope)
    publisher = _check_publisher(publisher)
    infos, contents = _read_entries(data)
    public_raw = public_key_of(private_raw)
    kid = key_id_of(public_raw)
    signature = Ed25519PrivateKey.from_private_bytes(private_raw).sign(_message(scope, kid, publisher, contents))
    record = {"format": FORMAT, "scope": scope, "key_id": kid, "publisher": publisher,
              "public_key": _b64(public_raw), "sig": _b64(signature)}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for info in infos:
            if info.filename != SIGNATURE_ENTRY:
                zf.writestr(info.filename, contents[info.filename])
        zf.writestr(SIGNATURE_ENTRY, json.dumps(record, ensure_ascii=False, indent=2))
    return out.getvalue()


# ---------------------------------------------------------------------- доверенные издатели

class TrustStore:
    """Открытые ключи издателей, которым доверяет пользователь (файл профиля, запись через safefile)."""

    def __init__(self, path, audit=None):
        self.path, self.audit = Path(path), audit
        self._lock = threading.Lock()

    def _load(self) -> list[dict]:
        if not self.path.is_file():
            return []
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
            keys = doc["keys"] if isinstance(doc, dict) and doc.get("version") == 1 else None
            if not isinstance(keys, list):
                raise ValueError
            out = []
            for k in keys:
                raw = _unb64(k["public_key"], 32)
                if k.get("key_id") != key_id_of(raw) or not all(isinstance(s, str) for s in k.get("scopes", [])):
                    raise ValueError
                out.append(k)
            return out
        except (OSError, ValueError, KeyError, TypeError, ContractError):
            raise ContractError("failed", f"список доверенных издателей повреждён: {self.path.name}") from None

    def _save(self, keys: list[dict]) -> None:
        from .safefile import write_text
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_text(self.path, json.dumps({"version": 1, "keys": keys}, ensure_ascii=False, indent=2) + "\n",
                   newline="\n")

    def list(self) -> list[dict]:
        with self._lock:
            return [dict(k, fingerprint=fingerprint(_unb64(k["public_key"], 32))) for k in self._load()]

    def get(self, key_id: str) -> dict | None:
        try:
            with self._lock:
                keys = self._load()
        except ContractError:
            return None                    # повреждённый список — не доверять никому
        return next((dict(k) for k in keys if k["key_id"] == key_id), None)

    def allows(self, key_id: str, scope: str) -> bool:
        k = self.get(key_id)
        return k is not None and any(s == "*" or s == scope for s in k.get("scopes", []))

    def add(self, public_key: str, publisher: str, scopes=("*",), *, actor: str = "user") -> dict:
        """Явное решение пользователя доверять ключу издателя для перечисленных областей."""
        raw = _unb64(public_key, 32)
        publisher = _check_publisher(publisher)
        if not publisher:
            raise ContractError("invalid_params", "укажите имя издателя")
        scopes = [s if s == "*" else _check_scope(s) for s in scopes] or ["*"]
        kid = key_id_of(raw)
        entry = {"key_id": kid, "public_key": _b64(raw), "publisher": publisher, "scopes": sorted(set(scopes)),
                 "added_at": _now(), "added_by": actor}
        with self._lock:
            keys = [k for k in self._load() if k["key_id"] != kid] + [entry]
            self._save(keys)
        if self.audit is not None:
            self.audit.record(actor, "signing.trust.add", f"key:{kid}", publisher=publisher,
                              scopes=",".join(entry["scopes"]))
        return dict(entry, fingerprint=fingerprint(raw))

    def remove(self, key_id: str, *, actor: str = "user") -> bool:
        with self._lock:
            keys = self._load()
            left = [k for k in keys if k["key_id"] != key_id]
            if len(left) == len(keys):
                return False
            self._save(left)
        if self.audit is not None:
            self.audit.record(actor, "signing.trust.remove", f"key:{key_id}")
        return True


# ---------------------------------------------------------------------- порт модуля

def _package_bytes(package) -> bytes:
    if isinstance(package, (bytes, bytearray)):
        return bytes(package)
    p = Path(package)
    try:
        if p.stat().st_size > MAX_PACKAGE_BYTES:
            raise ContractError("invalid_params", f"пакет больше {MAX_PACKAGE_BYTES} байт")
        return p.read_bytes()
    except OSError:
        raise ContractError("not_found", f"пакет не читается: {p.name}") from None


class ScopedSigning:
    """Порт ``signing`` модуля: проверка любого пакета; подпись своим ключом — при праве ``signing.sign``."""

    def __init__(self, trust: TrustStore, principal: str, *, permissions=None, secrets=None, namespace: str = "",
                 audit=None):
        self.trust, self.principal = trust, principal
        self._permissions, self._secrets, self._audit = permissions, secrets, audit
        self.namespace = namespace
        self.closed = False

    def _alive(self):
        if self.closed:
            raise ContractError("unavailable", "модуль отключён")

    def close(self):
        self.closed = True

    def verify_package(self, package, scope: str) -> dict:
        """Статус подписи пакета (путь или байты), вычисленный DKP OS; см. ``SignatureCheck``."""
        self._alive()
        return verify_bytes(_package_bytes(package), self.trust, scope).to_dict()

    def trusted(self, key_id: str, scope: str) -> bool:
        """Доверяет ли пользователь ключу для области сейчас (доверие могли снять после проверки)."""
        self._alive()
        return self.trust.allows(key_id, scope)

    def _may_sign(self, scope: str) -> None:
        if self._permissions is None or self._secrets is None or not self.namespace:
            raise ContractError("unavailable", "подпись недоступна: нет Secret Store или Permission Manager")
        d = self._permissions.check(self.principal, "signing.sign", scope)
        if not d.allowed:
            raise ContractError("permission_denied", f"модулю не одобрено право signing.sign для {scope}")

    def _private_key(self) -> bytes:
        name = f"{self.namespace}.{SECRET_NAME}"
        value = self._secrets.get(name, actor=self.principal)
        if value:
            return _unb64(value, 32)
        raw = generate_private_key()
        self._secrets.set(name, _b64(raw), actor=self.principal)
        if self._audit is not None:
            self._audit.record(self.principal, "signing.key.create", f"key:{key_id_of(public_key_of(raw))}")
        return raw

    def signing_key(self, scope: str) -> dict:
        """Открытая часть ключа модуля (создаётся при первом вызове) — для передачи пользователю."""
        self._alive()
        _check_scope(scope)
        self._may_sign(scope)
        public_raw = public_key_of(self._private_key())
        return {"key_id": key_id_of(public_raw), "public_key": _b64(public_raw),
                "fingerprint": fingerprint(public_raw)}

    def sign_bytes(self, package: bytes, scope: str, publisher: str = "") -> bytes:
        self._alive()
        _check_scope(scope)
        self._may_sign(scope)
        signed = sign_bytes(_package_bytes(package), self._private_key(), publisher or self.principal, scope)
        if self._audit is not None:
            self._audit.record(self.principal, "signing.sign", f"package:{hashlib.sha256(signed).hexdigest()[:16]}",
                               scope=scope)
        return signed
