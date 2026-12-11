"""Hybrid mode: decide which fields of an arbitrary user schema the rule extractors already know.

Deliberately conservative. Only top-level fields can be known. A field matches a rule value when its name,
``alias`` or string ``validation_alias`` (lower-cased, punctuation removed) is in the synonym table for the
page's record, the value is non-empty and passes the field's own type (so ``price: str`` or a nested model
never takes the rule's float). Heuristic or defaulted values (``in_stock``, ``remote``, article title and
summary, event status, ...) are never mapped. Known limitation: a field with the same name and type but a
different meaning (a 1-10 ``rating`` where the page uses 1-5) matches; use ``mode="llm"`` for such schemas.
"""

from __future__ import annotations

import copy
import functools
import re
from dataclasses import dataclass, field
from typing import Annotated, Any, Optional

from pydantic import AliasChoices, AliasPath, BaseModel, TypeAdapter, ValidationError, create_model
from pydantic.fields import FieldInfo

from omniscrape.models import ScrapeResult

TRUSTED_PRODUCT_SOURCES = {"structured", "embedded-json"}

# rule attribute -> normalised field names that mean the same thing
_PRODUCT = {
    "title": ("title", "name", "productname", "producttitle"), "price": ("price",),
    "currency": ("currency", "pricecurrency"), "brand": ("brand", "brandname"), "sku": ("sku",),
    "rating": ("rating", "averagerating"),
    "review_count": ("reviewcount", "reviewscount", "ratingcount", "numreviews"),
    "availability": ("availability",), "images": ("images", "imageurls"), "description": ("description",),
}
_ARTICLE = {
    "author": ("author", "authorname", "byline"),
    "published_date": ("publisheddate", "datepublished", "publishdate", "publishedat"),
    "modified_date": ("modifieddate", "datemodified", "updatedat"),
    "body_text": ("bodytext", "body", "articlebody"), "tags": ("tags", "keywords"),
}
_RECIPE = {
    "title": ("title", "name"), "description": ("description",), "author": ("author",), "images": ("images",),
    "ingredients": ("ingredients", "recipeingredient", "recipeingredients"),
    "instructions": ("instructions", "recipeinstructions", "steps"),
    "prep_time_minutes": ("preptimeminutes",), "cook_time_minutes": ("cooktimeminutes",),
    "total_time_minutes": ("totaltimeminutes",), "servings": ("servings", "recipeyield", "yield"),
    "calories": ("calories",), "cuisine": ("cuisine", "recipecuisine"),
    "category": ("category", "recipecategory"), "keywords": ("keywords",), "rating": ("rating",),
    "review_count": ("reviewcount", "ratingcount"),
}
_JOB = {
    "title": ("title", "jobtitle"),
    "company": ("company", "companyname", "hiringorganization", "employer"), "location": ("location",),
    "employment_type": ("employmenttype",), "date_posted": ("dateposted",), "valid_through": ("validthrough",),
    "salary_min": ("salarymin",), "salary_max": ("salarymax",), "salary_currency": ("salarycurrency",),
    "salary_period": ("salaryperiod",), "description": ("description",),
}
_EVENT = {
    "title": ("title", "name"), "description": ("description",), "start_date": ("startdate",),
    "end_date": ("enddate",), "location_name": ("locationname", "venue"), "address": ("address",),
    "organizer": ("organizer",), "price": ("price",), "currency": ("currency",), "ticket_url": ("ticketurl",),
    "images": ("images",),
}
_PAGE = {"url": ("url", "pageurl", "sourceurl"), "next_page": ("nextpage", "nextpageurl")}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _empty(v: Any) -> bool:
    return v is None or v == "" or v == [] or v == {}


def _from(record: Any, table: dict[str, tuple[str, ...]], trusted: Optional[Any] = None) -> list[tuple[tuple[str, ...], Any]]:
    out = []
    for attr, names in table.items():
        v = getattr(record, attr, None)
        if _empty(v) or (attr == "availability" and v == "unknown"):
            continue
        if trusted is not None and not trusted(attr):
            continue
        out.append((names, v))
    return out


def rule_candidates(page: ScrapeResult) -> list[tuple[tuple[str, ...], Any]]:
    """(accepted field names, value) pairs the rule extractors are confident about for this page."""
    out: list[tuple[tuple[str, ...], Any]] = []
    ct, ent = page.content_type, page.entities
    if ct == "product" and page.product is not None:
        sources = (page.product.metadata or {}).get("sources", {})
        out += _from(page.product, _PRODUCT, lambda a: sources.get(a) in TRUSTED_PRODUCT_SOURCES)
    elif ct == "article" and page.article is not None:
        out += _from(page.article, _ARTICLE)
    elif ct == "recipe" and ent.recipe is not None:
        out += _from(ent.recipe, _RECIPE)
    elif ct == "job" and len(ent.jobs) == 1:
        out += _from(ent.jobs[0], _JOB)
    elif ct == "event" and len(ent.events) == 1:
        out += _from(ent.events[0], _EVENT)
    if page.url:
        out.append((_PAGE["url"], page.url))
    if ent.next_page:
        out.append((_PAGE["next_page"], ent.next_page))
    return out


def input_key(info: FieldInfo, name: str) -> Optional[str]:
    """The key this field is filled by in ``model_validate``; ``None`` for AliasChoices / AliasPath."""
    va = info.validation_alias
    if isinstance(va, (AliasChoices, AliasPath)):
        return None
    if isinstance(va, str):
        return va
    return info.alias or name


@functools.lru_cache(maxsize=512)
def _adapter(schema: type[BaseModel], name: str) -> TypeAdapter[Any]:
    info = schema.model_fields[name]
    if not info.metadata:
        return TypeAdapter(info.annotation)
    return TypeAdapter(Annotated[(info.annotation, *info.metadata)])


@dataclass(frozen=True)
class FieldPlan:
    known: dict[str, Any] = field(default_factory=dict)      # field name -> validated value from rules
    missing: list[str] = field(default_factory=list)         # field names the model must fill
    key_of: dict[str, str] = field(default_factory=dict)     # field name -> input / JSON key
    warnings: list[str] = field(default_factory=list)


def plan_fields(page: ScrapeResult, schema: type[BaseModel], mode: str = "hybrid") -> FieldPlan:
    names = list(schema.model_fields)
    key_of: dict[str, str] = {}
    unmapped = False
    for n in names:
        k = input_key(schema.model_fields[n], n)
        if k is None:
            unmapped = True
        else:
            key_of[n] = k
    if mode == "llm":
        return FieldPlan(missing=names, key_of=key_of)
    if unmapped:
        return FieldPlan(
            missing=names, key_of=key_of,
            warnings=["schema uses AliasChoices/AliasPath: rule extraction disabled, the model fills every field"],
        )
    candidates = rule_candidates(page)
    known: dict[str, Any] = {}
    for n in names:
        info = schema.model_fields[n]
        accepted = {_norm(n)}
        for a in (info.alias, info.validation_alias):
            if isinstance(a, str):
                accepted.add(_norm(a))
        for cand_names, value in candidates:
            if accepted & set(cand_names):
                try:
                    known[n] = _adapter(schema, n).validate_python(value)
                except ValidationError:
                    pass
                break
    if known:
        # The field-level adapter skips class validators: drop known values the full schema would reject, so the
        # model is asked for them instead of failing the merge after a paid call.
        try:
            schema.model_validate({key_of[n]: v for n, v in known.items()})
        except ValidationError as e:
            bad = {err["loc"][0] for err in e.errors() if err["loc"] and err["type"] != "missing"}
            known = {n: v for n, v in known.items() if key_of[n] not in bad}
    return FieldPlan(known=known, missing=[n for n in names if n not in known], key_of=key_of)


def known_for_prompt(plan: FieldPlan, schema: type[BaseModel]) -> dict[str, Any]:
    return {plan.key_of[n]: _adapter(schema, n).dump_python(v, mode="json") for n, v in plan.known.items()}


@functools.lru_cache(maxsize=128)
def partial_schema(schema: type[BaseModel], missing: tuple[str, ...]) -> type[BaseModel]:
    """The user's schema reduced to the ``missing`` fields (aliases, constraints and config preserved)."""
    fields: dict[str, Any] = {n: (schema.model_fields[n].annotation, copy.copy(schema.model_fields[n])) for n in missing}
    return create_model(
        schema.__name__, __config__=schema.model_config, __doc__=schema.__doc__, __module__=schema.__module__,
        **fields,
    )
