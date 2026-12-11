"""json_schema_to_model: accepted shapes become pydantic models; everything else names the offending keyword."""

import datetime as dt
from typing import Optional

import pytest
from pydantic import ValidationError

from omniscrape.exceptions import ConfigError
from omniscrape.llm.jsonschema import json_schema_to_model
from omniscrape.llm.schema_gen import answer_model, field_specs


def obj(props, required=(), **extra):
    return {"type": "object", "properties": props, "required": list(required), **extra}


def test_scalars_required_optional_and_descriptions():
    M = json_schema_to_model(obj({
        "title": {"type": "string", "description": "the name"}, "price": {"type": "number"},
        "stock": {"type": "integer"}, "new": {"type": "boolean"},
    }, required=["title", "price"], title="Product"))
    assert M.__name__ == "Product"
    m = M(title="Mug", price=9.5)
    assert m.stock is None and m.new is None
    assert M.model_fields["title"].description == "the name"
    with pytest.raises(ValidationError):
        M(title="Mug")


def test_enum_const_formats_and_nullable_forms():
    M = json_schema_to_model(obj({
        "size": {"type": "string", "enum": ["S", "M"]}, "level": {"type": "integer", "enum": [1, 2]},
        "kind": {"const": "mug"}, "day": {"type": "string", "format": "date"},
        "at": {"type": "string", "format": "date-time"},
        "a": {"type": ["string", "null"]}, "b": {"anyOf": [{"type": "number"}, {"type": "null"}]},
    }, required=["size", "a"]))
    m = M(size="S", a=None, day="2024-01-02", at="2024-01-02T03:04:05")
    assert m.day == dt.date(2024, 1, 2) and m.a is None
    with pytest.raises(ValidationError):
        M(size="XL", a="x")
    assert M.model_fields["b"].annotation == Optional[float]


def test_constraints_become_pydantic_constraints():
    M = json_schema_to_model(obj({
        "name": {"type": "string", "minLength": 2, "maxLength": 5, "pattern": "^[a-z]+$"},
        "rating": {"type": "number", "minimum": 0, "maximum": 5}, "n": {"type": "integer", "exclusiveMinimum": 0},
        "tags": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 2},
    }, required=["name", "rating", "n", "tags"]))
    ok = {"name": "abc", "rating": 4, "n": 1, "tags": ["a"]}
    M(**ok)
    for bad in ({"name": "a"}, {"name": "ABC"}, {"rating": 6}, {"n": 0}, {"tags": []}, {"tags": ["a", "b", "c"]}):
        with pytest.raises(ValidationError):
            M(**{**ok, **bad})


def test_arrays_and_one_nested_level():
    M = json_schema_to_model(obj({
        "tags": {"type": "array", "items": {"type": "string"}},
        "seller": obj({"name": {"type": "string"}, "rating": {"type": "number"}}, required=["name"]),
        "reviews": {"type": "array", "items": obj({"author": {"type": "string"}, "stars": {"type": "integer"}},
                                                 required=["author"])},
    }, required=["tags", "reviews"]))
    m = M(tags=["a"], reviews=[{"author": "x"}], seller={"name": "S"})
    assert m.reviews[0].stars is None and m.seller.name == "S"


def test_odd_property_names_are_aliased_and_round_trip_by_alias():
    M = json_schema_to_model(obj({"Product Name": {"type": "string"}, "class": {"type": "string"},
                                  "1st": {"type": "string"}, "model_id": {"type": "string"}, "a-b": {"type": "string"},
                                  "a_b": {"type": "string"}}, required=["Product Name", "class", "1st"]))
    m = M.model_validate({"Product Name": "Mug", "class": "x", "1st": "y"})
    assert m.model_dump(by_alias=True, exclude_none=True) == {"Product Name": "Mug", "class": "x", "1st": "y"}
    assert len(set(M.model_fields)) == 6


def test_same_schema_gives_the_same_class():
    a = json_schema_to_model(obj({"x": {"type": "string"}}))
    b = json_schema_to_model(obj({"x": {"type": "string"}}))
    assert a is b and json_schema_to_model(obj({"x": {"type": "string"}}), name="Other") is not a


@pytest.mark.parametrize("schema,fragment", [
    ({"type": "array"}, "root"),
    (obj({"a": {"$ref": "#/$defs/x"}}), "$ref"),
    (obj({"a": {"oneOf": [{"type": "string"}]}}), "oneOf"),
    (obj({"a": {"allOf": []}}), "allOf"),
    (obj({"a": {"not": {}}}), "not"),
    (obj({"a": {"type": "string", "if": {}}}), "if"),
    (obj({"a": {"type": "object"}}), "properties"),
    (obj({"a": {"type": "string"}}, additionalProperties={"type": "string"}), "additionalProperties"),
    (obj({"a": {"type": "string"}}, patternProperties={}), "patternProperties"),
    (obj({"a": {"type": "array", "items": [{"type": "string"}]}}), "items"),
    (obj({"a": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}}), "type"),
    (obj({"a": obj({"b": obj({"c": {"type": "string"}})})}), "deeper"),
    (obj({"a": {"type": "array", "items": obj({"b": obj({"c": {"type": "string"}})})}}), "deeper"),
    (obj({"a": {"type": "string", "format": "email"}}), "format"),
    (obj({"a": {"type": "string", "enum": ["a", 1]}}), "enum"),
    (obj({"a": {"type": "null"}}), "type"),
    (obj({"a": {"type": ["string", "integer"]}}), "type"),
    (obj({"a": {"anyOf": [{"type": "string"}, {"type": "integer"}]}}), "anyOf"),
    (obj({"a": {"type": "string"}}, required=["zzz"]), "required"),
    (obj({"a": {"type": "string", "minimum": 1}}), "minimum"),
    (obj({}), "properties"),
    (obj({"a": {"type": "string", "pattern": "("}}), "pattern"),
])
def test_unsupported_schemas_raise_naming_the_problem(schema, fragment):
    with pytest.raises(ConfigError) as info:
        json_schema_to_model(schema)
    assert fragment in str(info.value) or "properties/" in str(info.value)


def test_error_message_includes_the_path():
    with pytest.raises(ConfigError, match=r"properties/a.*'\$ref'"):
        json_schema_to_model(obj({"a": {"$ref": "#/x"}}))


def test_limits():
    with pytest.raises(ConfigError):
        json_schema_to_model(obj({f"f{i}": {"type": "string"} for i in range(41)}))
    with pytest.raises(ConfigError):
        json_schema_to_model(obj({"x" * 65: {"type": "string"}}))
    with pytest.raises(ConfigError):
        json_schema_to_model(obj({"a": {"type": "string", "description": "d" * 2001}}))
    with pytest.raises(ConfigError):
        json_schema_to_model(obj({"a": {"type": "string", "enum": [str(i) for i in range(101)]}}))
    with pytest.raises(ConfigError, match="KiB"):
        json_schema_to_model(obj({"a": {"type": "string", "description": "d" * 1999}}, title="t" * 270_000))
    with pytest.raises(ConfigError):
        json_schema_to_model({"type": "object", "properties": {"a": {"type": "string"}}, "x": object()})


def test_converted_models_work_with_generate_schema_machinery():
    M = json_schema_to_model(obj({
        "title": {"type": "string"}, "tags": {"type": "array", "items": {"type": "string"}},
        "items": {"type": "array", "items": obj({"name": {"type": "string"}}, required=["name"])},
    }, required=["title", "items"]))
    assert [s.name for s in field_specs(M)] == ["title", "tags", "items"]
    anthropic = pytest.importorskip("anthropic")
    anthropic.transform_schema(answer_model(M))
