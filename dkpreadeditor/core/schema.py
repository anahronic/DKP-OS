# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Проверка данных по подмножеству JSON Schema (для параметров и результатов команд).

Поддерживается: ``type`` (object, string, integer, number, boolean, array, null, а также список
типов), ``properties``, ``required``, ``additionalProperties`` (bool), ``enum``, ``minimum``,
``maximum``, ``minLength``, ``maxLength``, ``items``, ``minItems``, ``maxItems``, ``default``.
Подмножества достаточно для описания команд. Схема остаётся валидной JSON Schema, поэтому её можно
без изменений отдавать ИИ-агентам и MCP (DKP-DEV-001.13).
"""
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


def validate(value: Any, schema: dict, path: str = "") -> Any:
    """Проверяет value; возвращает значение с подставленными default (для объектов). SchemaError — при ошибке."""
    if not schema:
        return value
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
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
                out[name] = sub["default"]
        return out
    return value


def object_schema(properties: dict | None = None, required=(), additional: bool = False) -> dict:
    """Удобный конструктор схемы параметров команды."""
    s = {"type": "object", "properties": dict(properties or {}), "additionalProperties": additional}
    if required:
        s["required"] = list(required)
    return s
