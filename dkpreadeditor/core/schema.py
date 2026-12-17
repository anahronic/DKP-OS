# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Проверка данных по подмножеству JSON Schema (для параметров и результатов команд).

Поддерживается: ``type`` (object, string, integer, number, boolean, array, null, а также список
типов), ``properties``, ``required``, ``additionalProperties`` (bool), ``enum``, ``minimum``,
``maximum``, ``minLength``, ``maxLength``, ``items``, ``minItems``, ``maxItems``, ``default``.
Подмножества достаточно для описания команд. Схема остаётся валидной JSON Schema, поэтому её можно
без изменений отдавать ИИ-агентам и MCP (DKP-DEV-001.13).

Правила (независимый аудит DKP-QA-001):
* NaN, +Infinity и -Infinity отклоняются в любом месте проверяемых данных — их нет в корректном JSON
  и они не должны попадать в вычислительные движки (QA-001-004);
* значение ``default`` подставляется **независимой копией** для каждого вызова и само проверяется по
  своей схеме (QA-001-005); ``check_schema`` проверяет схему при регистрации команды;
* ``freeze``/``thaw`` — глубоко неизменяемая копия схемы и обратное преобразование в обычный JSON.
"""
import math
from types import MappingProxyType
from typing import Any

_TYPES = {
    "object": dict, "string": str, "array": (list, tuple), "boolean": bool, "null": type(None),
}


class SchemaError(ValueError):
    def __init__(self, path: str, message: str):
        super().__init__(f"{path or '$'}: {message}")
        self.path, self.message = path or "$", message


def _is_type(value, t: str) -> bool:
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[t])


def freeze(obj):
    """Глубоко неизменяемая копия: dict → MappingProxyType, list/tuple → tuple."""
    if isinstance(obj, (dict, MappingProxyType)):
        return MappingProxyType({k: freeze(v) for k, v in obj.items()})
    if isinstance(obj, (list, tuple)):
        return tuple(freeze(v) for v in obj)
    return obj


def thaw(obj):
    """Обычная изменяемая JSON-структура — всегда новая копия (dict/list)."""
    if isinstance(obj, (dict, MappingProxyType)):
        return {k: thaw(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [thaw(v) for v in obj]
    return obj


def check_finite(value: Any, path: str = "") -> None:
    """Отклонить NaN и бесконечности на любом уровне вложенности (QA-001-004)."""
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SchemaError(path, f"недопустимое число {value!r} (NaN и бесконечность не входят в JSON)")
    elif isinstance(value, (dict, MappingProxyType)):
        for k, v in value.items():
            check_finite(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, (list, tuple)):
        for k, v in enumerate(value):
            check_finite(v, f"{path}[{k}]")


def check_schema(schema, path: str = "") -> None:
    """Проверить схему при регистрации: числовые границы конечны, значения default соответствуют своим
    подсхемам (QA-001-005). SchemaError — при ошибке."""
    if not schema:
        return
    for key in ("minimum", "maximum"):
        if key in schema:
            b = schema[key]
            if isinstance(b, bool) or not isinstance(b, (int, float)) or not math.isfinite(b):
                raise SchemaError(path, f"граница {key} должна быть конечным числом")
    if "default" in schema:
        try:
            validate(thaw(schema["default"]), {k: v for k, v in schema.items() if k != "default"}, path)
        except SchemaError as e:
            raise SchemaError(e.path, f"значение default не соответствует схеме: {e.message}") from None
    for name, sub in (schema.get("properties") or {}).items():
        check_schema(sub, f"{path}.{name}" if path else name)
    if "items" in schema:
        check_schema(schema["items"], f"{path}[]")


def validate(value: Any, schema: dict, path: str = "") -> Any:
    """Проверяет value; возвращает значение с подставленными default (для объектов). SchemaError — при ошибке."""
    if not path:
        check_finite(value)  # один раз для всей структуры, включая параметры без подсхем
    if not schema:
        return value
    t = schema.get("type")
    if t is not None:
        types = list(t) if isinstance(t, (list, tuple)) else [t]   # после freeze список типов — кортеж
        if not any(_is_type(value, x) for x in types):
            raise SchemaError(path, f"ожидался тип {t}, получено {type(value).__name__}")
    if "enum" in schema and value not in schema["enum"]:
        raise SchemaError(path, f"значение {value!r} не из {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise SchemaError(path, f"меньше минимума {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise SchemaError(path, f"больше максимума {schema['maximum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise SchemaError(path, f"длина меньше {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise SchemaError(path, f"длина больше {schema['maxLength']}")
    if isinstance(value, (list, tuple)):
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise SchemaError(path, f"элементов меньше {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise SchemaError(path, f"элементов больше {schema['maxItems']}")
        if "items" in schema:
            value = [validate(v, schema["items"], f"{path}[{k}]") for k, v in enumerate(value)]
    if isinstance(value, dict):
        props = schema.get("properties", {})
        out = dict(value)
        for name in schema.get("required", []):
            if name not in out:
                raise SchemaError(f"{path}.{name}" if path else name, "обязательный параметр отсутствует")
        if schema.get("additionalProperties") is False:
            extra = sorted(set(out) - set(props))
            if extra:
                raise SchemaError(path, f"неизвестные параметры: {', '.join(extra)}")
        for name, sub in props.items():
            p = f"{path}.{name}" if path else name
            if name in out:
                out[name] = validate(out[name], sub, p)
            elif "default" in sub:
                # независимая копия для каждого вызова и проверка по своей схеме (QA-001-005)
                out[name] = validate(thaw(sub["default"]), sub, p)
        return out
    return value


def object_schema(properties: dict | None = None, required=(), additional: bool = False) -> dict:
    """Удобный конструктор схемы параметров команды."""
    s = {"type": "object", "properties": dict(properties or {}), "additionalProperties": additional}
    if required:
        s["required"] = list(required)
    return s
