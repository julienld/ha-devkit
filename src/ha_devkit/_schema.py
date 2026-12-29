"""Compile typed tool signatures into a small, transport-independent JSON Schema subset."""

from __future__ import annotations

import inspect
import math
import re
from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass
from types import NoneType, UnionType
from typing import (
    Annotated,
    Any,
    Literal,
    NotRequired,
    Required,
    Union,
    get_args,
    get_origin,
    get_type_hints,
    is_typeddict,
)

type Schema = dict[str, Any]
_PRIMITIVES = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    NoneType: "null",
}


@dataclass(frozen=True, slots=True)
class Field:
    """Metadata for Annotated parameters and TypedDict members."""

    description: str = ""
    _: KW_ONLY
    minimum: int | float | None = None
    maximum: int | float | None = None
    exclusive_minimum: int | float | None = None
    exclusive_maximum: int | float | None = None
    min_length: int | None = None
    max_length: int | None = None
    pattern: str | None = None


def _number(value: Any) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _constrain(schema: Schema, field: Field) -> None:
    if not isinstance(field.description, str):
        raise TypeError("Field description must be a string")
    if field.description:
        schema["description"] = field.description

    # An annotation on Optional[T] constrains T only.
    target = schema["anyOf"][0] if "anyOf" in schema else schema
    kind = target["type"]
    for key, value in (
        ("minimum", field.minimum),
        ("maximum", field.maximum),
        ("exclusiveMinimum", field.exclusive_minimum),
        ("exclusiveMaximum", field.exclusive_maximum),
    ):
        if value is not None:
            if kind not in ("number", "integer") or not _number(value):
                raise TypeError(f"{key} requires a numeric type and finite bound")
            target[key] = value
    for key, value in (("minLength", field.min_length), ("maxLength", field.max_length)):
        if value is not None:
            if kind != "string" or type(value) is not int or value < 0:
                raise TypeError(f"{key} requires a string type and nonnegative integer bound")
            target[key] = value
    if ("minimum" in target and "exclusiveMinimum" in target) or (
        "maximum" in target and "exclusiveMaximum" in target
    ):
        raise TypeError("Choose one bound on each side")
    lo = target.get("minimum", target.get("exclusiveMinimum"))
    hi = target.get("maximum", target.get("exclusiveMaximum"))
    if lo is not None and hi is not None:
        if kind == "integer":
            lo = math.floor(lo) + 1 if "exclusiveMinimum" in target else math.ceil(lo)
            hi = math.ceil(hi) - 1 if "exclusiveMaximum" in target else math.floor(hi)
        elif lo == hi and ("exclusiveMinimum" in target or "exclusiveMaximum" in target):
            raise TypeError("Empty numeric interval")
        if lo > hi:
            raise TypeError("Empty numeric interval")
    if target.get("minLength", 0) > target.get("maxLength", math.inf):
        raise TypeError("minLength exceeds maxLength")
    if field.pattern is not None:
        if kind != "string" or not isinstance(field.pattern, str):
            raise TypeError("pattern requires a string type and string expression")
        try:
            re.compile(field.pattern)
        except re.PatternError as exc:
            raise TypeError("Invalid Field pattern") from exc
        target["pattern"] = field.pattern


def _hints(obj: Any) -> dict[str, Any]:
    try:
        return get_type_hints(obj, include_extras=True)
    except (NameError, SyntaxError) as exc:
        raise TypeError(
            "Unresolved tool annotations. Define named types at module level."
        ) from exc


def _object(properties: Schema, required: list[str]) -> Schema:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _record(cls: Any, parents: tuple[type, ...]) -> Schema:
    if cls in parents:
        raise TypeError("Recursive TypedDicts cannot be inlined")
    properties: Schema = {}
    required = []
    for name, hint in _hints(cls).items():
        mandatory = name in cls.__required_keys__
        # With postponed annotations __required_keys__ can miss explicit qualifiers.
        annotated = get_origin(hint) is Annotated
        outer = get_args(hint)[0] if annotated else hint
        qualifier = get_origin(outer)
        if qualifier in (Required, NotRequired):
            mandatory = qualifier is Required
            inner = get_args(outer)[0]
            hint = Annotated[inner, *get_args(hint)[1:]] if annotated else inner
        properties[name] = _compile(hint, (*parents, cls))
        if mandatory:
            required.append(name)
    return _object(properties, required)


def _compile(hint: Any, parents: tuple[type, ...] = ()) -> Schema:
    origin, args = get_origin(hint), get_args(hint)
    if origin is Annotated:
        if len(args) != 2 or not isinstance(args[1], Field):
            raise TypeError("Use one Field per Annotated type")
        schema = _compile(args[0], parents)
        _constrain(schema, args[1])
        return schema
    if origin in (Union, UnionType) and len(args) == 2 and NoneType in args:
        inner = args[0] if args[1] is NoneType else args[1]
        schema = _compile(inner, parents)
        nullable: Schema = {"anyOf": [schema, {"type": "null"}]}
        if "description" in schema:
            nullable["description"] = schema.pop("description")
        return nullable
    if origin is Literal and args:
        kind = type(args[0])
        if kind not in (str, int) or any(type(value) is not kind for value in args):
            raise TypeError("Literal must contain only strings or only integers")
        return {"type": "string" if kind is str else "integer", "enum": list(args)}
    if origin is list and len(args) == 1:
        return {"type": "array", "items": _compile(args[0], parents)}
    if is_typeddict(hint):
        return _record(hint, parents)
    if hint in _PRIMITIVES:
        return {"type": _PRIMITIVES[hint]}
    raise TypeError("Unsupported annotation for a tool field")


def parameters(fn: Callable[..., Any], *, context: bool = False) -> Schema:
    """Describe keyword inputs. A trusted positional ctx is supplied by the caller."""
    params = list(inspect.signature(fn, eval_str=False).parameters.values())
    if context:
        if (
            not params
            or params[0].name != "ctx"
            or params[0].kind
            not in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ):
            raise TypeError("A context tool requires a positional first argument named ctx")
        params.pop(0)
    hints = _hints(fn)
    properties: Schema = {}
    required = []
    for param in params:
        name = param.name
        if name in ("self", "cls", "ctx") or param.kind not in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            raise TypeError(f"Unsupported tool parameter {name}")
        if name not in hints:
            raise TypeError(f"Missing annotation for {name}")
        schema = _compile(hints[name])
        if param.default is inspect.Parameter.empty:
            required.append(name)
        else:
            default = param.default
            if type(default) not in (str, int, float, bool, NoneType):
                raise TypeError(f"Expected a scalar JSON default for {name}")
            try:
                validate(schema, default)
            except ValueError as exc:
                raise TypeError(f"Invalid default for {name}") from exc
            schema["default"] = default
        properties[name] = schema
    return _object(properties, required)


def result_schema(fn: Callable[..., Any]) -> Schema | None:
    """Expose a typed object return contract when one has been declared."""
    hint = _hints(fn).get("return", inspect.Signature.empty)
    if hint is inspect.Signature.empty or hint is dict:
        return None
    if get_origin(hint) is dict and (not get_args(hint) or get_args(hint)[0] is str):
        return None
    if not is_typeddict(hint):
        raise TypeError("Tool results must be a TypedDict or a dictionary with string keys")
    return _record(hint, ())


def validate(schema: Schema, data: Any) -> None:
    """Check the generated subset without coercion or echoing callers' data."""
    _validate(schema, data, "$")


def _validate(schema: Schema, data: Any, path: str) -> None:
    if "anyOf" in schema:
        if data is None:
            return
        schema = schema["anyOf"][0]
    kind = schema["type"]
    if kind == "object" and type(data) is dict:
        properties = schema["properties"]
        if any(type(key) is not str or key not in properties for key in data):
            raise ValueError(f"{path}: unexpected field")
        for name in schema["required"]:
            if name not in data:
                raise ValueError(f"{path}.{name}: missing required field")
        for name, value in data.items():
            _validate(properties[name], value, f"{path}.{name}")
        return
    if kind == "array" and type(data) is list:
        for index, value in enumerate(data):
            _validate(schema["items"], value, f"{path}[{index}]")
        return
    if kind == "string" and type(data) is str:
        if not schema.get("minLength", 0) <= len(data) <= schema.get("maxLength", math.inf):
            raise ValueError(f"{path}: invalid string length")
        if "pattern" in schema and not re.search(schema["pattern"], data):
            raise ValueError(f"{path}: string does not match pattern")
    elif (kind == "integer" and type(data) is int) or (kind == "number" and _number(data)):
        if (
            data <= schema.get("exclusiveMinimum", -math.inf)
            or data >= schema.get("exclusiveMaximum", math.inf)
            or not schema.get("minimum", -math.inf) <= data <= schema.get("maximum", math.inf)
        ):
            raise ValueError(f"{path}: outside permitted range")
    elif (kind == "boolean" and type(data) is bool) or (kind == "null" and data is None):
        return
    else:
        raise ValueError(f"{path}: expected {kind}")
    if "enum" in schema and data not in schema["enum"]:
        raise ValueError(f"{path}: outside permitted choices")
