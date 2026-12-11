"""``generate_schema``: a model writes CSS/XPath selectors for your pydantic schema once; later runs need no model.

The model sees a condensed DOM of 2+ sample pages (see ``dom.py``), answers with a fixed-depth structure keyed
by your field names, and every selector it proposes is validated on all the sample pages before it is accepted
(one repair round feeds the failures back). The result, a ``GeneratedSchema``, is plain JSON: save it, and
``extract_with`` applies it with lxml only, with fingerprint-based healing when a redesign moves things.
Model-written selectors are untrusted input: they are length-capped, compiled and timed, and only lxml ever
evaluates them.
"""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import enum
import functools
import json
import re
import sqlite3
import time
import types
import typing
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional, TypeVar, Union

import lxml.etree
from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict, Field, ValidationError, create_model

from omniscrape.classifier.detector import looks_like_spa, visible_text_length
from omniscrape.exceptions import (
    ConfigError,
    LLMBudgetError,
    LLMOutputError,
    LLMRefusalError,
    SchemaGenerationError,
    SchemaValidationError,
)
from omniscrape.llm.budget import LLMBudget
from omniscrape.llm.cache import LLMCache, schema_hash
from omniscrape.llm.dom import (
    DEFAULT_DOM_INPUT_TOKENS,
    build_dom_prompt,
    is_fragile_class,
    is_fragile_id,
    json_block,
    valid_attr_name,
)
from omniscrape.llm.input import PromptInput, build_retry_user, estimate_tokens
from omniscrape.llm.models import LLMUsage
from omniscrape.llm.pipeline import (
    Source,
    _bigger_max_tokens,
    _call,
    _fail,
    _make_run,
    _refusal,
    _Run,
    _to_page,
)
from omniscrape.llm.prompts import SCHEMA_PROMPT_VERSION
from omniscrape.llm.rules import _adapter, input_key
from omniscrape.models import FetchResult, ScrapeResult
from omniscrape.observability.logging import get_logger
from omniscrape.parsers.adaptive import NodeFingerprint, relocate_node
from omniscrape.parsers.selector import (
    Element,
    Selector,
    _coerce_extracted,
    _compiled_css,
    _extract_with_schema,
)

M = TypeVar("M", bound=BaseModel)
logger = get_logger("omniscrape.llm.schema_gen")

FORMAT_VERSION = 1
MAX_LEAVES = 40
MAX_SELECTOR_LEN = 300
SLOW_SECONDS = 1.0

Kind = Literal["text", "url", "number", "integer", "price", "date", "bool"]
_KIND_TO_TYPE = {"text": "text", "url": "url", "number": "float", "integer": "int", "price": "price",
                 "date": "date", "bool": "bool"}
_SPEC_KEYS = {"selector", "xpath", "type", "attr", "all", "schema"}
_CLASS_RE = re.compile(r"\.([A-Za-z_][\w-]*)")
_ID_RE = re.compile(r"#([A-Za-z_][\w-]*)")


# ------------------------------------------------------------------------------------------------ field specs
@dataclass(frozen=True)
class FieldSpec:
    name: str
    key: str                        # the key model_validate reads (alias or name)
    required: bool
    many: bool
    base: Any                       # scalar type, or the BaseModel class of a group
    label: str
    description: str = ""
    children: tuple[FieldSpec, ...] = ()
    has_default: bool = False       # the pydantic field has a default (or default factory)

    @property
    def group(self) -> bool:
        return isinstance(self.base, type) and issubclass(self.base, BaseModel)


def _strip_optional(ann: Any) -> tuple[Any, bool]:
    origin = typing.get_origin(ann)
    if origin is Union or origin is types.UnionType:
        args = typing.get_args(ann)
        rest = [a for a in args if a is not type(None)]
        if len(rest) != 1:
            raise ConfigError(f"unsupported field type {ann!r}: unions other than Optional are not supported")
        return rest[0], len(rest) != len(args)
    return ann, False


def _label(base: Any) -> str:
    if base is bool:
        return "boolean"
    if base is int:
        return "integer"
    if base is float:
        return "number"
    if base is dt.datetime:
        return "datetime"
    if base is dt.date:
        return "date"
    if typing.get_origin(base) is Literal:
        return f"one of {list(typing.get_args(base))}"
    if isinstance(base, type) and issubclass(base, enum.Enum):
        return f"one of {[m.value for m in base]}"
    return "string"


def _classify(info: Any, name: str, in_group: bool) -> FieldSpec:
    ann, optional = _strip_optional(info.annotation)
    many = False
    if typing.get_origin(ann) in (list, set, frozenset):
        many = True
        (ann,) = typing.get_args(ann) or (str,)
        ann, _ = _strip_optional(ann)
    va = info.validation_alias
    if isinstance(va, AliasPath):
        raise ConfigError(f"field {name!r}: AliasPath fields are not supported by generate_schema")
    if isinstance(va, AliasChoices):
        first = va.choices[0] if va.choices else None
        if not isinstance(first, str):
            raise ConfigError(f"field {name!r}: AliasChoices must start with a plain string alias")
        key = first
    else:
        key = input_key(info, name) or name
    required = info.is_required() and not optional
    has_default = not info.is_required()
    desc = info.description or ""
    if isinstance(ann, type) and issubclass(ann, BaseModel):
        if in_group:
            raise ConfigError(f"field {name!r}: only one level of nested models is supported")
        children = tuple(_classify(ci, cn, True) for cn, ci in ann.model_fields.items())
        return FieldSpec(name, key, required, many, ann, "list of records" if many else "record", desc, children,
                         has_default)
    scalar_ok = ann in (str, int, float, bool, dt.date, dt.datetime) or typing.get_origin(ann) is Literal or (
        isinstance(ann, type) and issubclass(ann, enum.Enum)
    )
    if not scalar_ok:
        raise ConfigError(f"field {name!r} has unsupported type {ann!r} (use str/int/float/bool/date, Enum, Literal, "
                          "list of those, or one level of nested models)")
    label = _label(ann)
    return FieldSpec(name, key, required, many, ann, f"list of {label}" if many else label, desc, (), has_default)


@functools.lru_cache(maxsize=128)
def field_specs(schema: type[BaseModel]) -> tuple[FieldSpec, ...]:
    specs = tuple(_classify(info, name, False) for name, info in schema.model_fields.items())
    leaves = sum(len(s.children) if s.group else 1 for s in specs)
    if leaves > MAX_LEAVES:
        raise ConfigError(f"schema has {leaves} fields; at most {MAX_LEAVES} are supported")
    return specs


def _allowed_kinds(spec: FieldSpec) -> list[str]:
    b = spec.base
    if b is bool:
        return ["bool"]
    if b is int:
        return ["integer"]
    if b is float:
        return ["number", "price"]
    if b in (dt.date, dt.datetime):
        return ["date"]
    return ["text", "url", "date"]


def fields_block(specs: Sequence[FieldSpec]) -> str:
    lines = []
    for s in specs:
        need = "required" if s.required else "optional"
        extra = f" - {s.description}" if s.description else ""
        if s.group:
            kids = "; ".join(
                f"{c.name} ({c.label}, {'required' if c.required else 'optional'}"
                f"{', ' + c.description if c.description else ''})" for c in s.children
            )
            lines.append(f"- {s.name} ({s.label}, {need}){extra}. Each record has: {kids}")
        else:
            lines.append(f"- {s.name} ({s.label}, {need}){extra}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------- answer model
class LeafAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    found: bool
    css: str                # length limits are enforced locally (check_selector, valid_attr_name): a
    xpath: str              # `maxLength` in the schema is rejected by some providers' strict mode
    attr: str
    kind: Kind
    example: str


@functools.lru_cache(maxsize=128)
def answer_model(schema: type[BaseModel]) -> type[BaseModel]:
    """The model's answer shape: one fixed-depth entry per field, keyed by the user's field names."""
    cfg = ConfigDict(extra="forbid")
    fields: dict[str, Any] = {}
    for s in field_specs(schema):
        if s.group:
            kid_fields: dict[str, Any] = {c.name: (LeafAnswer, ...) for c in s.children}
            kids = create_model(f"{s.name}_fields", __config__=cfg, **kid_fields)
            group = create_model(
                f"{s.name}_group", __config__=cfg, found=(bool, ...),
                css=(str, ...), xpath=(str, ...),
                fields=(kids, ...),
            )
            fields[s.name] = (group, ...)
        else:
            fields[s.name] = (LeafAnswer, ...)
    return create_model(f"{schema.__name__}Selectors", __config__=cfg, **fields)


# --------------------------------------------------------------------------------------- untrusted selectors
def _css_too_complex(q: str) -> Optional[str]:
    """Static caps for CSS that compiles to a pathological XPath (lxml cannot be interrupted once running)."""
    from cssselect import parse
    from cssselect.parser import CombinedSelector
    from cssselect.parser import Element as CssElement

    parsed = parse(q)
    if len(parsed) > 3:
        return "css has too many comma-separated selectors"
    if len(_STRUCTURAL_PSEUDO.findall(_QUOTED.sub("''", q))) > 2:
        return "css uses too many structural pseudo-classes (:nth-*, :first-*, :last-*, :only-*)"

    def walk(node: Any, counts: dict[str, int]) -> Optional[str]:
        if not isinstance(node, CombinedSelector):
            return None
        if node.combinator in ("~", "+"):
            return "css sibling combinators (~ and +) are not allowed"
        if node.combinator == " ":
            counts["descendant"] += 1
            for side in (node.selector, node.subselector):
                if isinstance(side, CssElement) and side.element is None:
                    return "css has a bare * next to a descendant combinator"
        return walk(node.selector, counts) or walk(node.subselector, counts)

    for sel in parsed:
        counts = {"descendant": 0}
        why = walk(sel.parsed_tree, counts)
        if why:
            return why
        if counts["descendant"] > 3:
            return "css has too many descendant combinators"
    return None


_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_STRUCTURAL_PSEUDO = re.compile(r":(?:nth-|first-|last-|only-)")
_SIBLING_AXIS = re.compile(r"(?:following|preceding)-sibling::([\w*:.-]+)(\[1\])?")
_PREDICATE_BANNED = ("//", "descendant", "ancestor", "-sibling::", "preceding", "following")


def _predicates(q: str) -> list[str]:
    """The text inside every ``[...]`` of a (quote-stripped) XPath, nested ones included."""
    out: list[str] = []
    stack: list[int] = []
    for i, ch in enumerate(q):
        if ch == "[":
            stack.append(i)
        elif ch == "]" and stack:
            out.append(q[stack.pop() + 1:i])
    return out


def _xpath_too_expensive(q: str) -> Optional[str]:
    """Static caps on XPath that evaluates in super-linear time (lxml cannot be interrupted once running)."""
    plain = _QUOTED.sub("''", q)               # string literals never count as structure
    if "$" in plain or "document(" in plain:
        return "xpath uses variables or document()"
    preds = _predicates(plain)
    if len(preds) > 4:
        return "xpath has too many predicates"
    for body in preds:
        if any(bad in body for bad in _PREDICATE_BANNED):
            return "xpath has a descendant, ancestor or sibling search inside a predicate"
    if plain.count("//") > 3 or plain.count("|") > 2:
        return "xpath is too complex (too many descendant steps or unions)"
    if re.search(r"(?<![-\w])(preceding|following)::", plain):
        return "xpath uses the preceding/following axes (slow); use ...-sibling::name[1] or a css selector"
    for m in _SIBLING_AXIS.finditer(plain):
        if not m.group(2):
            return "xpath sibling axes must select a single neighbour, e.g. following-sibling::span[1]"
    if re.search(r"(?<![-\w])(count|id)\(", plain) or re.search(r"(?<![:\w-])[A-Za-z_][\w-]*:(?!:)[\w-]+\(", plain):
        return "xpath uses a disallowed function"
    return None


def check_selector(query: str, *, xpath: bool, nested: bool = False) -> Optional[str]:
    """Why a model-written selector is unacceptable, or ``None``. Nothing is executed beyond compiling."""
    q = query.strip()
    if not q:
        return "empty selector"
    if len(q) > MAX_SELECTOR_LEN:
        return f"selector longer than {MAX_SELECTOR_LEN} characters"
    try:
        if xpath:
            why = _xpath_too_expensive(q)
            if why:
                return why
            if nested and not q.startswith("."):
                return "a nested xpath must be relative and start with '.'"
            lxml.etree.XPath(q)
        else:
            if "::" in q:
                return "use element selectors only (no ::text / ::attr); put the attribute in attr"
            _compiled_css(q)
            why = _css_too_complex(q)
            if why:
                return why
    except Exception as e:
        return f"invalid {'xpath' if xpath else 'css'}: {str(e)[:80]}"
    if not xpath:
        for tok in _CLASS_RE.findall(q):
            if is_fragile_class(tok):
                return f"fragile generated class name {tok!r}"
        for tok in _ID_RE.findall(q):
            if is_fragile_id(tok):
                return f"fragile generated id {tok!r}"
    return None


def _leaf_spec(ans: Any, spec: FieldSpec, nested: bool) -> tuple[Optional[dict[str, Any]], Optional[str], list[str]]:
    """(selector spec | None, problem | None, warnings) for one leaf answer."""
    warnings: list[str] = []
    if not ans.found:
        return None, ("model reported the field as not found" if spec.required else None), warnings
    use_css = bool(ans.css.strip())
    q = ans.css.strip() if use_css else ans.xpath.strip()
    problem = check_selector(q, xpath=not use_css, nested=nested)
    if problem is None and ans.attr and not valid_attr_name(ans.attr):
        problem = f"invalid attribute name {ans.attr!r}"
    if problem:
        return None, problem, warnings
    allowed = _allowed_kinds(spec)
    kind = ans.kind
    if kind not in allowed:
        warnings.append(f"{spec.name}: kind {kind!r} does not fit a {spec.label} field; using {allowed[0]!r}")
        kind = allowed[0]
    d: dict[str, Any] = {"selector" if use_css else "xpath": q, "type": _KIND_TO_TYPE[kind]}
    if ans.attr:
        d["attr"] = ans.attr
    if spec.many:
        d["all"] = True
    return d, None, warnings


def build_selectors(
    answer: BaseModel, specs: Sequence[FieldSpec]
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Turn the model's answer into a ``Selector.extract`` dict plus (problems, warnings)."""
    selectors: dict[str, Any] = {}
    problems: list[dict[str, Any]] = []
    warnings: list[str] = []

    def problem(name: str, text: str, required: bool) -> None:
        if required:
            problems.append({"field": name, "page": 0, "problem": text})
        else:
            warnings.append(f"{name}: dropped ({text})")

    for s in specs:
        ans = getattr(answer, s.name)
        if not s.group:
            d, why, w = _leaf_spec(ans, s, False)
            warnings += w
            if d is not None:
                selectors[s.name] = d
            elif why:
                problem(s.name, why, s.required)
            continue
        if not ans.found:
            if s.required:
                problem(s.name, "model reported the field as not found", True)
            continue
        use_css = bool(ans.css.strip())
        q = ans.css.strip() if use_css else ans.xpath.strip()
        why = check_selector(q, xpath=not use_css)
        if why:
            problem(s.name, why, s.required)
            continue
        nested: dict[str, Any] = {}
        for c in s.children:
            d, cwhy, w = _leaf_spec(getattr(ans.fields, c.name), c, True)
            warnings += w
            if d is not None:
                nested[c.name] = d
            elif cwhy:
                problem(f"{s.name}.{c.name}", cwhy, c.required)
        if nested:
            selectors[s.name] = {"selector" if use_css else "xpath": q, "all": s.many, "schema": nested}
        else:
            problem(s.name, "no usable selector for any field of the record", s.required)
    return selectors, problems, warnings


# --------------------------------------------------------------------------------------------- applying
def _empty(v: Any) -> bool:
    return v is None or v == "" or v == [] or v == {}


def _items_of(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _matches(node: Any, spec: dict[str, Any]) -> list[Any]:
    xp = spec.get("xpath")
    return list(node.xpath(xp) if xp else node.css(spec["selector"]))


def _safe_matches(node: Any, spec: dict[str, Any]) -> list[Any]:
    try:
        return _matches(node, spec)
    except Exception:
        return []


def _value_from(el: Element, spec: dict[str, Any]) -> Any:
    attr, kind = spec.get("attr"), spec.get("type")
    raw = el.get(attr) if attr else el.text
    if kind == "url" and raw:
        raw = el.urljoin(str(raw).strip())
    return _coerce_extracted(raw, kind)


def _heal(root: Any, url: str, spec: dict[str, Any], fp: NodeFingerprint) -> Any:
    node = relocate_node(root, fp)
    if node is None:
        return None
    nested = spec.get("schema")
    if nested is None:
        return _value_from(Element(node, url), spec)
    if not spec.get("all"):
        return _extract_with_schema(Element(node, url), nested)
    items = [c for c in node if isinstance(c.tag, str)]
    if not items:
        return []
    dominant = Counter(c.tag for c in items).most_common(1)[0][0]
    return [_extract_with_schema(Element(c, url), nested) for c in items if c.tag == dominant]


def apply_selectors(
    sel: Selector, selectors: dict[str, Any], fingerprints: dict[str, dict[str, Any]], heal: bool
) -> tuple[dict[str, Any], list[str], list[str]]:
    """(values by field name, relocated field names, warnings). Healing never mutates ``selectors``."""
    values: dict[str, Any] = {}
    relocated: list[str] = []
    warnings: list[str] = []
    url = getattr(sel, "url", "") or ""
    for name, spec in selectors.items():
        val = _extract_with_schema(sel, {name: spec})[name]
        fp = fingerprints.get(name)
        if heal and _empty(val) and fp is not None:
            healed = _heal(sel.root, url, spec, NodeFingerprint(fp))
            if not _empty(healed):
                val = healed
                relocated.append(name)
        nested = spec.get("schema")
        if nested is not None and isinstance(val, list) and val:
            for cname in nested:
                if all(_empty(item.get(cname)) for item in val if isinstance(item, dict)):
                    warnings.append(f"schema looks stale for {name}.{cname}: regenerate it")
        values[name] = val
    return values, relocated, warnings


def _to_inputs(values: dict[str, Any], specs: Sequence[FieldSpec]) -> dict[str, Any]:
    """Map extracted values (keyed by field name) to the keys ``model_validate`` reads.

    A missing value is omitted when the field has a default (so pydantic applies it), becomes ``[]`` for a
    list field, and ``None`` for an ``Optional`` field that has no default.
    """
    out: dict[str, Any] = {}
    for s in specs:
        v = values.get(s.name)
        if v is None:
            if s.has_default:
                continue
            if s.many:
                out[s.key] = []
            elif not s.required:
                out[s.key] = None
            continue
        if s.group:
            def one(d: Any, s: FieldSpec = s) -> Any:
                if not isinstance(d, dict):
                    return d
                return {c.key: d.get(c.name) for c in s.children if c.name in d and not (
                    d.get(c.name) is None and c.has_default)}

            v = [one(x) for x in v] if isinstance(v, list) else one(v)
        out[s.key] = v
    return out


# ------------------------------------------------------------------------------------------- validation
def _norm(v: Any) -> str:
    return " ".join(str(v).split()).casefold()[:100]


def _problem(field: str, page: int, text: str, matches: int = 0, sample: Any = "") -> dict[str, Any]:
    return {"field": field, "page": page, "problem": text, "matches": matches, "sample": str(sample)[:80]}


def _too_big(first: Any, page_len: int) -> bool:
    if not isinstance(first, Element):
        return False
    if first.tag in ("html", "body"):
        return True
    n = len(first.text)
    return n > 500 and page_len > 0 and n / page_len > 0.5


@dataclass
class _Eval:
    values: list[dict[str, Any]]
    hard: list[dict[str, Any]]
    soft: list[dict[str, Any]]
    selectors: dict[str, Any]
    warnings: list[str]
    fingerprints: dict[str, dict[str, Any]]
    coverage: dict[str, float]

    def score(self) -> tuple[int, float, int]:
        return len(self.hard), -sum(self.coverage.values()), len(self.soft)


def _check_leaf(
    spec: FieldSpec, owner: type[BaseModel], name: str, sp: dict[str, Any], sel: Selector, page_no: int,
    page_len: int, required: bool, example: str,
) -> tuple[Any, list[dict[str, Any]], list[dict[str, Any]]]:
    hard: list[dict[str, Any]] = []
    soft: list[dict[str, Any]] = []
    t0 = time.perf_counter()
    try:
        matches = _matches(sel, sp)
        value = _extract_with_schema(sel, {name: sp})[name]
    except Exception as e:
        return None, [_problem(name, page_no, f"selector failed: {str(e)[:80]}")], soft
    if time.perf_counter() - t0 > SLOW_SECONDS:
        hard.append(_problem(name, page_no, "selector is too slow", len(matches)))
    if _empty(value):
        if required:
            hard.append(_problem(name, page_no, "no value found", len(matches)))
        return value, hard, soft
    if matches and _too_big(matches[0], page_len):
        hard.append(_problem(name, page_no, "selector matches most of the page", len(matches), value))
    try:
        _adapter(owner, spec.name).validate_python(value)
    except ValidationError:
        hard.append(_problem(name, page_no, f"value does not fit the {spec.label} type", len(matches), value))
    if not spec.many and len(matches) > 1:
        attr = sp.get("attr")
        distinct = {
            _norm((m.get(attr) or "") if attr and isinstance(m, Element) else (m.text if isinstance(m, Element) else m))
            for m in matches
        }
        if len(distinct) > 1:
            soft.append(_problem(name, page_no, "selector is ambiguous: several different elements match",
                                 len(matches), value))
    if page_no == 1 and example and not spec.many:
        a, b = _norm(example), _norm(value)
        if a and b and a not in b and b not in a:
            soft.append(_problem(name, page_no, "value differs from the example the model gave", len(matches), value))
    return value, hard, soft


def _check_group(
    s: FieldSpec, sp: dict[str, Any], sel: Selector, page_no: int, page_len: int, bad_children: set[str]
) -> tuple[Any, list[dict[str, Any]]]:
    hard: list[dict[str, Any]] = []
    t0 = time.perf_counter()
    try:
        matches = _matches(sel, sp)
        val = _extract_with_schema(sel, {s.name: sp})[s.name]
    except Exception as e:
        return None, [_problem(s.name, page_no, f"selector failed: {str(e)[:80]}")]
    if time.perf_counter() - t0 > SLOW_SECONDS:
        hard.append(_problem(s.name, page_no, "selector is too slow"))
    items = val if isinstance(val, list) else ([val] if isinstance(val, dict) else [])
    if not items:
        if s.required:
            hard.append(_problem(s.name, page_no, "no records found", 0))
        return val, hard
    if matches and _too_big(matches[0], page_len):
        hard.append(_problem(s.name, page_no, "record selector matches most of the page", len(matches)))
    for c in s.children:
        if c.name not in sp["schema"]:
            if c.required:
                hard.append(_problem(f"{s.name}.{c.name}", page_no, "no selector for a required field"))
            continue
        nonempty = sum(1 for it in items if isinstance(it, dict) and not _empty(it.get(c.name)))
        if c.required and nonempty / len(items) < 0.8:
            hard.append(_problem(f"{s.name}.{c.name}", page_no,
                                 f"empty in {len(items) - nonempty} of {len(items)} records", len(items)))
        for it in items:
            v = it.get(c.name) if isinstance(it, dict) else None
            if _empty(v):
                continue
            try:
                _adapter(s.base, c.name).validate_python(v)
            except ValidationError:
                if c.required:
                    hard.append(_problem(f"{s.name}.{c.name}", page_no, f"value does not fit the {c.label} type",
                                         len(items), v))
                else:
                    bad_children.add(f"{s.name}.{c.name}")
                break
    return val, hard


def evaluate(
    pages: Sequence[ScrapeResult], schema: type[BaseModel], specs: Sequence[FieldSpec], selectors: dict[str, Any],
    answer: BaseModel, pre_problems: list[dict[str, Any]], pre_warnings: list[str], *, min_coverage: float,
) -> _Eval:
    """Run every selector on every sample page and collect hard (blocking) and soft problems."""
    selectors = copy.deepcopy(selectors)
    warnings = list(pre_warnings)
    soft: list[dict[str, Any]] = []
    bad_children: set[str] = set()
    fps: dict[str, dict[str, Any]] = {}
    field_hard: dict[str, list[dict[str, Any]]] = {}
    all_values: list[dict[str, Any]] = []
    sels = [Selector(p.html, url=p.url) for p in pages]
    by_name = {s.name: s for s in specs}

    for page_no, sel in enumerate(sels, start=1):
        page_len = len(" ".join(sel.root.text_content().split()))
        values: dict[str, Any] = {}
        for s in specs:
            sp = selectors.get(s.name)
            if sp is None:
                continue
            if s.group:
                val, h = _check_group(s, sp, sel, page_no, page_len, bad_children)
            else:
                example = getattr(getattr(answer, s.name), "example", "")
                val, h, so = _check_leaf(s, schema, s.name, sp, sel, page_no, page_len, s.required, example)
                soft += so
            values[s.name] = val
            field_hard.setdefault(s.name, []).extend(h)
            if s.name not in fps:
                m = _safe_matches(sel, sp)
                if m and isinstance(m[0], Element):
                    if s.group:
                        node = m[0]._node
                        anchor = node.getparent() if s.many else node
                        if anchor is not None and str(anchor.tag).lower() not in ("body", "html"):
                            fps[s.name] = NodeFingerprint.from_node(anchor).to_dict()
                    elif not s.many:
                        fps[s.name] = NodeFingerprint.from_node(m[0]._node).to_dict()
        all_values.append(values)

    for s in specs:      # optional record children that never match (or never fit their type) are dropped
        if not s.group or s.name not in selectors:
            continue
        nested = selectors[s.name]["schema"]
        for c in s.children:
            if c.required or c.name not in nested:
                continue
            seen = any(
                isinstance(it, dict) and not _empty(it.get(c.name)) for v in all_values for it in _items_of(v.get(s.name))
            )
            if not seen or f"{s.name}.{c.name}" in bad_children:
                nested.pop(c.name, None)
                warnings.append(f"{s.name}.{c.name}: dropped ({'type mismatch' if seen else 'matched nothing'})")
                for v in all_values:
                    for it in _items_of(v.get(s.name)):
                        if isinstance(it, dict):
                            it.pop(c.name, None)
        if not nested:
            field_hard.setdefault(s.name, []).append(_problem(s.name, 0, "no usable selector for any record field"))
    for s in specs:      # an optional selector that finds nothing on any sample page is almost surely wrong
        if not s.required and s.name in selectors and all(_empty(v.get(s.name)) for v in all_values):
            field_hard.setdefault(s.name, []).append(_problem(s.name, 0, "matched nothing on any sample page"))
    hard = list(pre_problems)
    for fname, probs in field_hard.items():
        if not probs:
            continue
        if by_name[fname].required:
            hard += probs
        else:                      # an optional field that cannot be validated is dropped, not fatal
            selectors.pop(fname, None)
            fps.pop(fname, None)
            warnings.append(f"{fname}: dropped ({probs[0]['problem']})")
            for v in all_values:
                v.pop(fname, None)
    for page_no, values in enumerate(all_values, start=1):
        try:
            schema.model_validate(_to_inputs(values, specs))
        except ValidationError as e:
            for err in e.errors():
                loc = str(err["loc"][0]) if err["loc"] else "?"
                name = next((s.name for s in specs if s.key == loc), loc)
                if not any(h["field"].split(".")[0] == name and h["page"] == page_no for h in hard):
                    hard.append(_problem(name, page_no, f"schema validation: {err['msg'][:80]}"))

    for s in specs:
        if s.required and s.name not in selectors and not any(h["field"].split(".")[0] == s.name for h in hard):
            hard.append(_problem(s.name, 0, "no selector for a required field"))
    n = max(1, len(pages))
    coverage: dict[str, float] = {}
    for s in specs:
        bad_pages = {h["page"] for h in hard if h["field"].split(".")[0] == s.name and h["page"] != 0}
        coverage[s.name] = (n - len(bad_pages)) / n if s.name in selectors else 0.0
    if min_coverage < 1.0:      # a required field may fail on a few pages
        hard = [h for h in hard if h["page"] == 0 or coverage.get(h["field"].split(".")[0], 0.0) < min_coverage]
    return _Eval(all_values, hard, soft, selectors, warnings, fps, coverage)


# -------------------------------------------------------------------------------------------- result type
class FieldReport(BaseModel):
    field: str
    pages: int
    pages_ok: int
    coverage: float
    problems: list[str] = Field(default_factory=list)


class GeneratedSchema(BaseModel):
    """Selectors written once by a model, validated on sample pages and reusable without any model."""

    format_version: int = FORMAT_VERSION
    schema_name: str = ""
    schema_hash: str = ""
    selectors: dict[str, Any] = Field(default_factory=dict)          # exactly what Selector.extract accepts
    fingerprints: dict[str, dict[str, Any]] = Field(default_factory=dict)
    report: list[FieldReport] = Field(default_factory=list)
    pages_validated: int = 0
    dom_truncated: bool = False
    rendered_tier: int = 1
    usage: LLMUsage = Field(default_factory=LLMUsage)
    model: str = ""
    requested_model: str = ""
    provider: str = ""
    prompt_version: str = SCHEMA_PROMPT_VERSION
    warnings: list[str] = Field(default_factory=list)

    def to_selector_schema(self) -> dict[str, Any]:
        """A deep copy of the selector dict, usable directly with ``Selector.extract``."""
        return json.loads(json.dumps(self.selectors))

    def save(self, path: Union[str, Path]) -> None:
        Path(path).write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Union[str, Path]) -> GeneratedSchema:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("format_version") != FORMAT_VERSION:
            raise ConfigError(f"unsupported generated-schema format_version {data.get('format_version')!r}")
        gen = cls.model_validate(data)
        gen.verify()
        return gen

    def verify(self) -> None:
        """Re-run the selector safety checks (a file may have been edited or written by someone else)."""
        def check(name: str, spec: Any, nested: bool) -> None:
            if not isinstance(spec, dict):
                raise ConfigError(f"{name}: selector spec must be an object")
            unknown = sorted(set(spec) - _SPEC_KEYS)
            if unknown:                      # `regex` (ReDoS on page text), `default`, `required`, ...
                raise ConfigError(f"{name}: unsupported key(s) {unknown} in a generated selector spec")
            if spec.get("type") not in _KIND_TO_TYPE.values():
                raise ConfigError(f"{name}: unsupported type {spec.get('type')!r}")
            if spec.get("schema") is not None and not isinstance(spec["schema"], dict):
                raise ConfigError(f"{name}: schema must be an object")
            if "selector" in spec and "xpath" in spec:
                raise ConfigError(f"{name}: give either selector or xpath, not both")
            q, is_xpath = (spec["xpath"], True) if spec.get("xpath") else (spec.get("selector"), False)
            if not isinstance(q, str):
                raise ConfigError(f"{name}: no selector")
            why = check_selector(q, xpath=is_xpath, nested=nested)
            if why is None and spec.get("attr") and not valid_attr_name(str(spec["attr"])):
                why = "invalid attribute name"
            if why:
                raise ConfigError(f"{name}: {why}")
            for cname, cspec in (spec.get("schema") or {}).items():
                check(f"{name}.{cname}", cspec, True)

        for fname, fspec in self.selectors.items():
            check(fname, fspec, False)

    def apply(
        self, source: Union[str, FetchResult, ScrapeResult, Selector], *, url: Optional[str] = None, heal: bool = True
    ) -> tuple[dict[str, Any], list[str]]:
        """Run the selectors on a page (no network, no model). Returns (values by field name, warnings)."""
        sel = _as_selector(source, url)
        values, relocated, warnings = apply_selectors(sel, self.selectors, self.fingerprints, heal)
        if relocated:
            warnings.append(f"relocated by fingerprint after a page change: {', '.join(relocated)}")
        return values, warnings


def _as_selector(source: Any, url: Optional[str]) -> Selector:
    if isinstance(source, Selector):
        return source
    if isinstance(source, (FetchResult, ScrapeResult)):
        return Selector(source.html, url=url or source.url)
    if isinstance(source, str) and source.lstrip("\ufeff").lstrip().startswith("<"):
        return Selector(source, url=url or "")
    raise ConfigError("extract_with needs HTML, a FetchResult, a ScrapeResult or a Selector (it never fetches)")


def extract_with(
    generated: GeneratedSchema, source: Union[str, FetchResult, ScrapeResult, Selector], schema: type[M], *,
    url: Optional[str] = None, heal: bool = True,
) -> M:
    """Apply a generated schema to a page and validate into ``schema``. No network, no model."""
    specs = field_specs(schema)
    if generated.schema_hash and generated.schema_hash != schema_hash(schema):
        logger.warning("generated schema was made for a different version of this pydantic schema")
    missing = [s.name for s in specs if s.required and s.name not in generated.selectors]
    if missing:
        raise ConfigError(f"the generated schema has no selectors for required fields: {missing}")
    values, warnings = generated.apply(source, url=url, heal=heal)
    try:
        return schema.model_validate(_to_inputs(values, specs))
    except ValidationError as e:
        raise SchemaValidationError(
            f"extracted values do not fit {schema.__name__}: {e.error_count()} errors",
            {"errors": e.errors(include_url=False, include_context=False), "warnings": warnings},
        ) from e


# ------------------------------------------------------------------------------------------------ driver
async def _ask(run: _Run, prompt: PromptInput, model_cls: type[BaseModel]) -> tuple[BaseModel, LLMUsage, str]:
    """One answer from the model (cache first), with the pipeline's single retry for bad or truncated output."""
    key = run.cache.make_key(prompt, model_cls, run.provider) if run.cache is not None else None
    if run.cache is not None and key is not None:
        try:
            entry = run.cache.get(key)
            if entry is not None:
                try:
                    return model_cls.model_validate_json(entry.raw), LLMUsage(), entry.model
                except ValidationError:
                    run.cache.delete(key)
        except sqlite3.Error as e:
            logger.warning("result cache unavailable", extra={"extra": {"error": str(e)}})
    c = await _call(run.budget, run.provider, prompt.system, prompt.user, model_cls, None, prompt.est_tokens)
    total = c.usage
    if c.refused:
        raise _refusal(c.refusal or c.stop_reason or "refusal", total)
    if c.stop_reason == "model_context_window_exceeded":
        raise _fail("input exceeded the model's context window; lower max_input_tokens", c, total)
    parsed = c.parsed
    if parsed is None:
        if c.truncated:
            current = getattr(run.provider, "max_tokens", None) or 8192
            bigger = _bigger_max_tokens(run.provider)
            if bigger is None or bigger <= current:
                raise _fail("model output was cut off and no larger output limit is available", c, total)
            c2 = await _call(run.budget, run.provider, prompt.system, prompt.user, model_cls, bigger, prompt.est_tokens)
        else:
            err = c.error or "no parsed output"
            c2 = await _call(
                run.budget, run.provider, prompt.system, build_retry_user(prompt, err), model_cls, None,
                prompt.est_tokens + estimate_tokens(err[:2000]),
            )
        total = total + c2.usage
        if c2.refused:
            raise _refusal(c2.refusal or "refusal", total)
        if c2.parsed is None:
            raise _fail(f"model output did not match the answer schema: {c2.error or c2.stop_reason}", c2, total)
        c, parsed = c2, c2.parsed
    if run.cache is not None and key is not None and c.raw_text:
        try:
            run.cache.put(key, c.raw_text, c.model, total)
        except sqlite3.Error as e:      # never lose a paid answer to a cache error
            logger.warning("result cache write failed", extra={"extra": {"error": str(e)}})
    return parsed, total, c.model or getattr(run.provider, "model", "")


def _report(ev: _Eval, specs: Sequence[FieldSpec], n_pages: int) -> list[FieldReport]:
    out = []
    for s in specs:
        probs = [h for h in ev.hard + ev.soft if h["field"].split(".")[0] == s.name]
        out.append(FieldReport(
            field=s.name, pages=n_pages, pages_ok=round(ev.coverage.get(s.name, 0.0) * n_pages),
            coverage=round(ev.coverage.get(s.name, 0.0), 3),
            problems=sorted({f"{p['problem']} (page {p['page']})" if p["page"] else p["problem"] for p in probs}),
        ))
    return out


async def generate_schema(
    sources: Sequence[Source],
    schema: type[M],
    *,
    provider: Any = None,
    client: Any = None,
    cache: Union[None, bool, str, Path, LLMCache] = None,
    budget: Optional[LLMBudget] = None,
    instructions: Optional[str] = None,
    max_input_tokens: int = DEFAULT_DOM_INPUT_TOKENS,
    prompt_pages: int = 2,
    min_pages: int = 2,
    min_coverage: float = 1.0,
    max_repairs: int = 1,
) -> GeneratedSchema:
    """Have a model write selectors for ``schema`` from sample pages of one site, validated on all of them.

    ``sources`` are URLs, HTML strings, ``FetchResult`` or ``ScrapeResult`` objects, at least ``min_pages``.
    The pages' condensed DOM is sent to the provider. Server-rendered HTML is required (fetch JavaScript
    sites with a browser tier first). Raises ``SchemaGenerationError`` when no valid selectors are found.
    """
    if len(sources) < max(2, min_pages):
        raise ConfigError("generate_schema needs at least 2 sample pages to validate selectors on")
    if not 0.0 < min_coverage <= 1.0:
        raise ConfigError("min_coverage must be in (0, 1]")
    specs = field_specs(schema)
    model_cls = answer_model(schema)
    run = _make_run(
        schema, provider=provider, mode="llm", client=client, cache=cache, budget=budget, instructions=instructions,
        input_mode="auto", max_input_tokens=max_input_tokens,
    )
    from omniscrape.crawler.throttle import DomainThrottle

    run.throttle = DomainThrottle(per_domain_concurrency=2)
    try:
        pages = list(await asyncio.gather(*(_to_page(run, s, None) for s in sources)))
        for p in pages:
            if visible_text_length(p.html) < 200 and looks_like_spa(p.html):
                raise ConfigError(
                    f"{p.url or 'a page'} looks like an empty JavaScript shell; fetch it with a browser (tier=2) first"
                )
        block = fields_block(specs)
        total = LLMUsage()
        best: Optional[tuple[_Eval, str]] = None
        previous: Optional[str] = None
        report: Optional[str] = None
        truncated = False
        skipped: Optional[str] = None
        for attempt in range(max_repairs + 1):
            prompt = await asyncio.to_thread(
                build_dom_prompt, pages, block, instructions=instructions, max_input_tokens=max_input_tokens,
                prompt_pages=prompt_pages, previous=previous, report=report,
            )
            truncated = truncated or prompt.truncated
            try:
                answer, usage, model_name = await _ask(run, prompt, model_cls)
            except (LLMBudgetError, LLMOutputError, LLMRefusalError) as e:
                if attempt > 0 and best is not None and not best[0].hard:
                    skipped = f"repair round skipped: {e.message}"      # keep the usable first answer
                    break
                raise
            total = total + usage
            selectors, pre_problems, pre_warnings = build_selectors(answer, specs)
            ev = await asyncio.to_thread(
                evaluate, pages, schema, specs, selectors, answer, pre_problems, pre_warnings,
                min_coverage=min_coverage,
            )
            if best is None or ev.score() < best[0].score():
                best = (ev, model_name)
            if not ev.hard and not ev.soft:
                break
            previous = json_block(answer.model_dump())
            report = json_block(list(ev.hard + ev.soft)[:40])
        assert best is not None
        ev, model_name = best
        gen = GeneratedSchema(
            schema_name=schema.__name__, schema_hash=schema_hash(schema), selectors=ev.selectors,
            fingerprints=ev.fingerprints, report=_report(ev, specs, len(pages)), pages_validated=len(pages),
            dom_truncated=truncated, rendered_tier=max((p.fetcher_tier for p in pages), default=1), usage=total,
            model=model_name, requested_model=getattr(run.provider, "model", ""),
            provider=getattr(run.provider, "name", ""), warnings=list(ev.warnings),
        )
        if skipped:
            gen.warnings.append(skipped)
        if ev.soft:
            gen.warnings.append(f"{len(ev.soft)} soft validation issues remain (ambiguous or unexpected values)")
        if ev.hard:
            raise SchemaGenerationError(
                "could not generate selectors that validate on the sample pages",
                {"report": list(ev.hard)[:40], "usage": total.model_dump(), "generated": gen.model_dump()},
            )
        return gen
    finally:
        await run.aclose()


def generate_schema_sync(sources: Sequence[Source], schema: type[M], **kwargs: Any) -> GeneratedSchema:
    """Blocking ``generate_schema``. Any provider's ``aclose()`` runs on the same event loop as its calls."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise ConfigError("generate_schema_sync cannot run inside an event loop; use `await generate_schema(...)`")
    provider = kwargs.get("provider")

    async def go() -> GeneratedSchema:
        try:
            return await generate_schema(sources, schema, **kwargs)
        finally:
            closer = getattr(provider, "aclose", None) if provider is not None else None
            if closer is not None:
                await closer()

    return asyncio.run(go())
