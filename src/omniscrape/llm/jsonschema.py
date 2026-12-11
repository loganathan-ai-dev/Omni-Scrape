"""A restricted JSON Schema -> pydantic converter, so the CLI and MCP can take a schema file.

Supported: an object with ``properties`` whose values are string / number / integer / boolean, arrays of those,
ONE nested object level (scalar or scalar-array properties), arrays of such objects, ``enum`` / ``const``
(becoming ``Literal``), ``format: date | date-time``, nullable (``type: [T, "null"]`` or ``anyOf`` with null),
``required``, ``description`` and the common value constraints. Anything else raises ``ConfigError`` naming the
keyword and its path, so a schema is never silently half-understood. That is exactly the shape
``generate_schema`` and the hybrid rules understand.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import keyword
import re
from collections.abc import Mapping
from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, create_model

from omniscrape.exceptions import ConfigError

MAX_BYTES = 256 * 1024
MAX_LEAVES = 40
MAX_NAME = 64
MAX_DESCRIPTION = 2000
MAX_ENUM = 100
MAX_ENUM_VALUE = 200

_IGNORED = {"$schema", "$id", "examples", "default", "title", "$comment"}
_COMMON = {"type", "description", "enum", "const", "anyOf", "format"} | _IGNORED
_STRING_KEYS = {"minLength", "maxLength", "pattern"}
_NUMBER_KEYS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}
_ARRAY_KEYS = {"items", "minItems", "maxItems"}
_OBJECT_KEYS = {"properties", "required", "additionalProperties"}
_SCALARS = {"string": str, "number": float, "integer": int, "boolean": bool}


def _list_of(item: Any) -> Any:
    return list[item]


def _fail(path: str, keyword_: str, why: str = "is not supported") -> ConfigError:
    return ConfigError(f"JSON Schema {path or '<root>'}: {keyword_!r} {why}")


def _identifier(name: str, taken: set[str]) -> tuple[str, Optional[str]]:
    """(python field name, alias or None). Odd names are snake-cased and aliased back to the original."""
    ok = (
        name.isidentifier() and not keyword.iskeyword(name) and not name.startswith(("_", "model_"))
        and name not in dir(BaseModel) and name not in taken
    )
    if ok:
        return name, None
    base = re.sub(r"[^0-9a-zA-Z]+", "_", name).strip("_").lower() or "field"
    if base[0].isdigit():
        base = f"f_{base}"
    if keyword.iskeyword(base) or base.startswith("model_") or base in dir(BaseModel):
        base = f"f_{base}"
    candidate, i = base, 2
    while candidate in taken:
        candidate = f"{base}_{i}"
        i += 1
    return candidate, name


def _allowed_keys(kind: str) -> set[str]:
    return _COMMON | {
        "string": _STRING_KEYS, "number": _NUMBER_KEYS, "integer": _NUMBER_KEYS, "boolean": set(),
        "array": _ARRAY_KEYS, "object": _OBJECT_KEYS,
    }.get(kind, set())


def _unwrap_nullable(node: dict[str, Any], path: str) -> tuple[dict[str, Any], bool]:
    nullable = False
    t = node.get("type")
    if isinstance(t, list):
        kinds = [k for k in t if k != "null"]
        if len(kinds) != 1:
            raise _fail(path, "type", "may only be a single type, optionally with null")
        nullable = "null" in t
        node = {**node, "type": kinds[0]}
    if "anyOf" in node:
        options = node["anyOf"]
        rest = [o for o in options if not (isinstance(o, dict) and o.get("type") == "null")]
        if not isinstance(options, list) or len(rest) != 1 or len(rest) == len(options):
            raise _fail(path, "anyOf", "is only supported as [schema, {type: null}]")
        outer = {k: v for k, v in node.items() if k != "anyOf"}
        node = {**rest[0], **outer}
        nullable = True
    return node, nullable


def _literal(values: list[Any], path: str) -> Any:
    if not values or len(values) > MAX_ENUM:
        raise _fail(path, "enum", f"must have 1 to {MAX_ENUM} values")
    if not (all(isinstance(v, str) for v in values) or all(isinstance(v, int) and not isinstance(v, bool) for v in values)):
        raise _fail(path, "enum", "values must be all strings or all integers")
    if any(isinstance(v, str) and len(v) > MAX_ENUM_VALUE for v in values):
        raise _fail(path, "enum", f"values must be at most {MAX_ENUM_VALUE} characters")
    return Literal[tuple(values)]


def _scalar(node: dict[str, Any], path: str) -> tuple[Any, dict[str, Any]]:
    """(annotation, Field kwargs) for a scalar schema node."""
    kind = node.get("type")
    if "const" in node:
        return _literal([node["const"]], path), {}
    if "enum" in node:
        if kind not in (None, "string", "integer"):
            raise _fail(path, "enum", "is only supported for string or integer types")
        return _literal(list(node["enum"]), path), {}
    if kind not in _SCALARS:
        raise _fail(path, "type", f"must be one of {sorted(_SCALARS)}, array or object (got {kind!r})")
    ann: Any = _SCALARS[kind]
    kw: dict[str, Any] = {}
    if kind == "string":
        fmt = node.get("format")
        if fmt == "date":
            ann = dt.date
        elif fmt == "date-time":
            ann = dt.datetime
        elif fmt is not None:
            raise _fail(path, "format", f"{fmt!r} is not supported (use date or date-time)")
        for src, dst in (("minLength", "min_length"), ("maxLength", "max_length"), ("pattern", "pattern")):
            if src in node and ann is str:
                kw[dst] = node[src]
        if "pattern" in kw:
            try:
                TypeAdapter(Annotated[str, Field(pattern=kw["pattern"])])
            except Exception as e:
                raise _fail(path, "pattern", f"is not a valid regular expression ({str(e)[:60]})") from e
    elif kind in ("number", "integer"):
        for src, dst in (("minimum", "ge"), ("maximum", "le"), ("exclusiveMinimum", "gt"), ("exclusiveMaximum", "lt")):
            if src in node:
                if not isinstance(node[src], (int, float)) or isinstance(node[src], bool):
                    raise _fail(path, src, "must be a number")
                kw[dst] = node[src]
    return ann, kw


def _check_keys(node: dict[str, Any], kind: str, path: str) -> None:
    for k in node:
        if k not in _allowed_keys(kind):
            raise _fail(path, k)


class _Builder:
    def __init__(self) -> None:
        self.leaves = 0

    def leaf(self, path: str) -> None:
        self.leaves += 1
        if self.leaves > MAX_LEAVES:
            raise ConfigError(f"JSON Schema has more than {MAX_LEAVES} fields")

    def field(self, node: Any, path: str, nested_ok: bool, parent: str, name: str) -> tuple[Any, dict[str, Any], bool]:
        """(annotation, Field kwargs, nullable)."""
        if not isinstance(node, dict):
            raise ConfigError(f"JSON Schema {path}: a property schema must be an object")
        node, nullable = _unwrap_nullable(node, path)
        kind = node.get("type")
        desc = node.get("description")
        if desc is not None and (not isinstance(desc, str) or len(desc) > MAX_DESCRIPTION):
            raise _fail(path, "description", f"must be a string of at most {MAX_DESCRIPTION} characters")
        kw: dict[str, Any] = {"description": desc} if desc else {}
        if kind == "array":
            _check_keys(node, "array", path)
            items = node.get("items")
            if not isinstance(items, dict):
                raise _fail(path, "items", "must be a single schema (tuple items are not supported)")
            inner, inner_nullable = _unwrap_nullable(items, f"{path}/items")
            ikind = inner.get("type")
            if ikind == "object":
                if not nested_ok:
                    raise _fail(path, "items", "only one level of nested objects is supported")
                ann: Any = _list_of(self.model(inner, f"{path}/items", f"{parent}_{name}"))
            else:
                _check_keys(inner, ikind or "", f"{path}/items")
                self.leaf(path)
                sc, _ = _scalar(inner, f"{path}/items")
                ann = _list_of(Optional[sc] if inner_nullable else sc)
            for src, dst in (("minItems", "min_length"), ("maxItems", "max_length")):
                if src in node:
                    kw[dst] = node[src]
            return ann, kw, nullable
        if kind == "object":
            _check_keys(node, "object", path)
            if not nested_ok:
                raise _fail(path, "type", "a nested object here is deeper than the one supported level")
            return self.model(node, path, f"{parent}_{name}"), kw, nullable
        _check_keys(node, kind or "", path)
        self.leaf(path)
        ann, extra = _scalar(node, path)
        kw.update(extra)
        return ann, kw, nullable

    def model(self, node: dict[str, Any], path: str, title: str, root: bool = False) -> type[BaseModel]:
        _check_keys(node, "object", path)
        props = node.get("properties")
        if not isinstance(props, dict) or not props:
            raise _fail(path, "properties", "must be a non-empty object")
        extra_props = node.get("additionalProperties", False)
        if extra_props not in (False, None):
            raise _fail(path, "additionalProperties", "must be false (or omitted)")
        required = node.get("required", [])
        if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
            raise _fail(path, "required", "must be a list of property names")
        unknown = [r for r in required if r not in props]
        if unknown:
            raise _fail(path, "required", f"names unknown properties {unknown}")
        taken: set[str] = set()
        fields: dict[str, Any] = {}
        aliased = False
        for pname, pnode in props.items():
            if not isinstance(pname, str) or not pname or len(pname) > MAX_NAME:
                raise ConfigError(f"JSON Schema {path}: property names must be 1-{MAX_NAME} characters")
            ppath = f"{path}/properties/{pname}"
            ann, kw, nullable = self.field(pnode, ppath, root, title, pname)
            fname, alias = _identifier(pname, taken)
            taken.add(fname)
            if alias:
                kw["alias"] = alias
                aliased = True
            if pname in required:
                fields[fname] = (Optional[ann] if nullable else ann, Field(..., **kw))
            else:
                fields[fname] = (Optional[ann], Field(None, **kw))
        cfg = ConfigDict(populate_by_name=True) if aliased else ConfigDict()
        name = re.sub(r"\W+", "_", title).strip("_") or "Extracted"
        if name[0].isdigit():
            name = f"M_{name}"
        try:
            return create_model(name, __config__=cfg, **fields)
        except Exception as e:      # e.g. an invalid regex pattern
            raise ConfigError(f"JSON Schema {path}: cannot build a model ({str(e)[:120]})") from e


@functools.lru_cache(maxsize=64)
def _convert(canonical: str, name: Optional[str]) -> type[BaseModel]:
    schema = json.loads(canonical)
    if not isinstance(schema, dict):
        raise ConfigError("JSON Schema must be an object")
    if schema.get("type") != "object":
        raise _fail("", "type", "of the root must be 'object'")
    title = name or (schema.get("title") if isinstance(schema.get("title"), str) else None) or "Extracted"
    return _Builder().model(schema, "", str(title)[:MAX_NAME], root=True)


def json_schema_to_model(schema: Mapping[str, Any], *, name: Optional[str] = None) -> type[BaseModel]:
    """Convert a restricted JSON Schema to a pydantic model (cached; equal schemas give the same class).

    Dump results with ``model_dump(by_alias=True)`` so renamed fields come back under their original keys.
    """
    try:
        canonical = json.dumps(schema, separators=(",", ":"))      # property order is kept: it is the field order
    except (TypeError, ValueError) as e:
        raise ConfigError(f"JSON Schema is not valid JSON data: {e}") from e
    if len(canonical.encode()) > MAX_BYTES:
        raise ConfigError(f"JSON Schema is larger than {MAX_BYTES // 1024} KiB")
    return _convert(canonical, name)
