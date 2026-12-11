"""Hybrid field planning: which fields of an arbitrary schema the rule extractors know."""

from typing import Optional

from pydantic import AliasChoices, BaseModel, Field

from omniscrape.client import build_scrape_result
from omniscrape.llm.rules import known_for_prompt, partial_schema, plan_fields
from omniscrape.models import FetchResult

LD = ('{"@context":"https://schema.org","@type":"Product","name":"Mug","brand":{"@type":"Brand","name":"Acme"},'
      '"offers":{"@type":"Offer","price":"9.5","priceCurrency":"USD"}}')
PRODUCT = (f'<html><head><title>Mug</title><script type="application/ld+json">{LD}</script></head>'
           "<body><h1>Mug</h1><p>$9.50</p></body></html>")
URL = "https://s.com/p"


def page(html=PRODUCT, url=URL):
    return build_scrape_result(FetchResult(url=url, status_code=200, html=html))


class Mug(BaseModel):
    name: str
    price: float
    currency: Optional[str] = None
    material: Optional[str] = None


def test_json_ld_fills_name_price_and_currency():
    plan = plan_fields(page(), Mug)
    assert plan.known == {"name": "Mug", "price": 9.5, "currency": "USD"} and plan.missing == ["material"]


def test_dom_only_values_are_not_known():
    html = "<html><body><h1>Mug</h1><p>Price: $9.50</p></body></html>"
    plan = plan_fields(page(html), Mug)
    assert "price" not in plan.known


def test_type_mismatch_and_nested_models_are_left_to_the_model():
    class Brand(BaseModel):
        name: str

    class Odd(BaseModel):
        price: str          # rule has a float: not accepted for a str field
        brand: Brand        # nested model: never known
        name: str

    plan = plan_fields(page(), Odd)
    assert "price" not in plan.known and "brand" not in plan.known and plan.known["name"] == "Mug"


def test_alias_is_matched_and_prompt_uses_the_alias_key():
    class Aliased(BaseModel):
        title: str = Field(alias="productName")
        price: float

    plan = plan_fields(page(), Aliased)
    assert plan.known["title"] == "Mug" and plan.key_of["title"] == "productName"
    assert known_for_prompt(plan, Aliased) == {"productName": "Mug", "price": 9.5}


def test_alias_choices_turns_rules_off_with_a_warning():
    class Multi(BaseModel):
        name: str = Field(validation_alias=AliasChoices("name", "title"))

    plan = plan_fields(page(), Multi)
    assert plan.known == {} and plan.missing == ["name"] and plan.warnings


def test_llm_mode_ignores_rules():
    plan = plan_fields(page(), Mug, mode="llm")
    assert plan.known == {} and plan.missing == list(Mug.model_fields)


def test_unset_defaults_are_never_filled():
    class Stock(BaseModel):
        in_stock: bool
        availability: str

    plan = plan_fields(page(), Stock)
    assert plan.known == {} and plan.missing == ["in_stock", "availability"]


def test_page_level_url_maps_on_any_page():
    class U(BaseModel):
        url: str
        summary: str

    plan = plan_fields(page("<html><body><p>hello</p></body></html>"), U)
    assert plan.known == {"url": URL} and plan.missing == ["summary"]


def test_recipe_single_job_and_event_map_and_two_jobs_do_not():
    recipe = ('<script type="application/ld+json">{"@type":"Recipe","name":"Soup","recipeIngredient":["a","b"],'
              '"recipeInstructions":[{"@type":"HowToStep","text":"Boil"}]}</script>')

    class R(BaseModel):
        name: str
        ingredients: list[str]

    pg = page(f"<html><head>{recipe}</head><body><h1>Soup</h1></body></html>")
    assert pg.content_type == "recipe"
    assert plan_fields(pg, R).known == {"name": "Soup", "ingredients": ["a", "b"]}

    def job(n):
        return ('<script type="application/ld+json">{"@type":"JobPosting","title":"Dev N","hiringOrganization":'
                '{"name":"Acme"},"description":"x"}</script>').replace("N", str(n))

    class J(BaseModel):
        title: str
        company: str

    one = page(f"<html><head>{job(1)}</head><body><h1>Dev</h1></body></html>")
    assert one.content_type == "job" and plan_fields(one, J).known["company"] == "Acme"
    two = page(f"<html><head>{job(1)}{job(2)}</head><body><h1>Jobs</h1></body></html>")
    assert "company" not in plan_fields(two, J).known


def test_partial_schema_keeps_aliases_constraints_and_config():
    class Strict(BaseModel):
        model_config = {"extra": "forbid"}
        title: str = Field(alias="productName", min_length=2, description="the name")
        rating: float = Field(ge=0, le=5)
        other: str

    part = partial_schema(Strict, ("title", "rating"))
    assert list(part.model_fields) == ["title", "rating"] and part.model_config.get("extra") == "forbid"
    js = part.model_json_schema()
    assert "productName" in js["properties"] and js["properties"]["rating"]["maximum"] == 5
    assert list(Strict.model_fields) == ["title", "rating", "other"]     # the original is untouched
