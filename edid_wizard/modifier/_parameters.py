"""Decode JSON values against the public edit function's signature.

Only the registered edit functions are callable. Type annotations also supply
the operation catalog, so the GUI and CLI describe the same values they read.
"""

from __future__ import annotations

import inspect
import math
import re
from collections.abc import Callable, Mapping, Sequence
from functools import cache
from types import NoneType, UnionType
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

from ..parser import EdidData
from ..timing import MANUAL_FIELD_TYPES

Setter = Callable[..., EdidData]
_ROW_KEYS = {
    "set_standard_timings": ("h_active", "aspect_ratio", "refresh_rate"),
    "set_cvt_timings": ("v_active", "aspect_ratio", "preferred_rate", "rates", "reduced_blanking"),
    "set_hdmi_3d": ("svd_index", "structure_type", "detail"),
    "set_hdr_dynamic": ("metadata_type", "flags_hex"),
    "set_infoframes": ("infoframe_type", "oui", "flags_hex"),
    "set_display_device": ("x", "y"),
    "set_speaker_locations": ("channel", "speaker_id", "active", "coordinates"),
    "set_room_configuration": ("channel", "speaker_id", "active", "coordinates"),
    "set_hdmi_audio": ("format_code", "channels", "sample_rates_khz", "format_flags"),
}


@cache
def _fields(setter: Setter) -> dict[str, tuple[Any, inspect.Parameter]]:
    types = get_type_hints(setter, localns={"EdidData": EdidData})
    params = list(inspect.signature(setter).parameters.values())[1:]
    return {param.name: (types[param.name], param) for param in params}


def _describe(t: Any) -> dict[str, Any]:
    origin = get_origin(t)
    args = get_args(t)
    if origin in (Union, UnionType):
        choices = [_describe(a) for a in args if a is not NoneType]
        result: dict[str, Any] = choices[0] if len(choices) == 1 else {"type": "union", "choices": choices}
        if NoneType in args:
            result["nullable"] = True
        return result
    if origin is Literal:
        return {"type": "enum", "choices": list(args)}
    if origin in (list, Sequence):
        return {"type": "list", "item": _describe(args[0])}
    if origin is tuple:
        return {"type": "tuple", "items": [_describe(a) for a in args if a is not Ellipsis]}
    if origin in (dict, Mapping):
        return {"type": "object", "value": _describe(args[1])}
    return {"type": "hex" if t is bytes else t.__name__}


def describe_parameters(setter: Setter) -> dict[str, dict[str, Any]]:
    result = {}
    for name, (t, param) in _fields(setter).items():
        spec = _describe(t)
        spec["required"] = param.default is inspect.Parameter.empty
        if not spec["required"]:
            spec.pop("nullable", None)
        if not spec["required"] and param.default is not None:
            spec["default"] = param.default.hex() if isinstance(param.default, bytes) else param.default
        if name == "manual":
            spec["value"] = _describe(int | float | bool)
            spec["fields"] = {key: _describe(kind) for key, kind in MANUAL_FIELD_TYPES.items()}
        elif spec["type"] == "list" and spec["item"]["type"] == "tuple":
            spec["keys"] = list(_ROW_KEYS[setter.__name__])
        elif name == "formats" and setter.__name__ == "set_video_formats":
            fields = {"rid": _describe(int), "rates": _describe(list[int])}
            spec["keys"] = list(fields)
            spec["item"]["fields"] = fields
        result[name] = spec
    return result


_TYPE_LABELS: dict[str, str] = {
    "int": "int (a whole number)",
    "bool": "a boolean (true or false)",
    "str": "text",
    "float": "a finite number",
    "hex": "even-length hexadecimal bytes (0-9, a-f)",
    "list": "a list",
    "tuple": "a fixed-length list",
    "object": "an object (key-value map)",
}


def _type_hint(t: Any) -> str:
    desc = _describe(t)
    kind = desc["type"]
    if kind == "enum":
        choices = ", ".join(map(repr, desc["choices"]))
        return f"one of {choices}"
    if kind == "union":
        return " or ".join(_type_hint(a) for a in get_args(t) if a is not NoneType)
    return str(_TYPE_LABELS.get(kind, kind))


def _field_label(key: str) -> str:
    return key if ("[" in key or "." in key) else key.replace("_", " ")


def _decode(key: str, value: Any, t: Any) -> Any:
    origin, args = get_origin(t), get_args(t)
    if origin in (UnionType, Union):
        if value is None and NoneType in args:
            return None
        choices = [a for a in args if a is not NoneType]
        if len(choices) == 1:
            return _decode(key, value, choices[0])
        for ty in choices:
            try:
                return _decode(key, value, ty)
            except ValueError:
                pass
        expected = " or ".join(_type_hint(ty) for ty in choices)
        raise ValueError(f"Invalid value for {_field_label(key)}: expected {expected}")
    if origin is Literal:
        if any(type(value) is type(k) and value == k for k in args):
            return value
        allowed = ", ".join(map(repr, args))
        raise ValueError(f"Field {key!r} must be one of {allowed}")
    if t is object or t is Any:
        # The inner fields of a manual timing are validated by calculate_timing.
        return value
    if t is int and type(value) is int or t is bool and type(value) is bool:
        return value
    if t is str and isinstance(value, str):
        return value
    if t is float and type(value) in (int, float):
        try:
            if math.isfinite(value):
                return value
        except OverflowError:
            pass
        raise ValueError(f"{_field_label(key)} must be a finite number (not NaN or Infinity)")
    if t is bytes and isinstance(value, str) and re.fullmatch(r"(?:[0-9a-fA-F]{2})*", value):
        return bytes.fromhex(value)
    if origin in (list, Sequence) and isinstance(value, list):
        return [_decode(f"{key}[{i}]", v, args[0]) for i, v in enumerate(value)]
    if origin is tuple and isinstance(value, list):
        if len(args) == 2 and args[1] is Ellipsis:
            args = (args[0],) * len(value)
        if len(value) != len(args):
            raise ValueError(f"{_field_label(key)} requires {len(args)} values, got {len(value)}")
        return tuple(_decode(f"{key}[{i}]", v, args[i]) for i, v in enumerate(value))
    if origin in (Mapping, dict) and isinstance(value, dict):
        return {_decode(key, k, args[0]): _decode(f"{key}.{k}", v, args[1]) for k, v in value.items()}
    raise ValueError(f"Field {key!r} must be {_type_hint(t)}")


def _timing_rows(rows: Any, keys: tuple[str, ...]) -> list[Any]:
    if not isinstance(rows, list):
        raise ValueError("Expected a list of timing entries")
    expected_keys = set(keys)
    result = []
    for row in rows:
        if isinstance(row, dict):
            row_keys = set(row)
            if row_keys != expected_keys:
                missing = sorted(expected_keys - row_keys)
                extra = sorted(row_keys - expected_keys)
                details: list[str] = []
                if missing:
                    details.append(f"missing {', '.join(missing)}")
                if extra:
                    details.append(f"unexpected {', '.join(extra)}")
                suffix = f" ({'; '.join(details)})" if details else ""
                raise ValueError(f"Timing fields must be {', '.join(keys)}{suffix}")
            row = [row[k] for k in keys]
        result.append(row)
    return result


def parameters(setter: Setter, params: dict[str, Any], *, label: str | None = None) -> dict[str, Any]:
    fields = _fields(setter)
    unexpected = params.keys() - fields.keys()
    if unexpected:
        op_label = label if label is not None else setter.__name__.replace("_", " ")
        unknown = ", ".join(sorted(unexpected))
        if fields:
            valid = ", ".join(sorted(fields))
            raise ValueError(f"Unknown parameter for {op_label}: {unknown}. Valid parameters: {valid}")
        raise ValueError(f"Unknown parameter for {op_label}: {unknown}. This operation takes no parameters")
    result: dict[str, Any] = {}
    for name, (ty, param) in fields.items():
        if name not in params:
            if param.default is inspect.Parameter.empty:
                friendly = _field_label(name)
                detail = f" ({friendly})" if friendly != name else ""
                raise ValueError(f"Missing required parameter {name!r}{detail}")
            continue
        value = params[name]
        if name == "timings" and setter.__name__ in _ROW_KEYS:
            value = _timing_rows(value, _ROW_KEYS[setter.__name__])
        if value is None and param.default is not inspect.Parameter.empty:
            raise ValueError(f"Omit optional field {name!r} instead of sending null")
        result[name] = _decode(name, value, ty)
    return result
