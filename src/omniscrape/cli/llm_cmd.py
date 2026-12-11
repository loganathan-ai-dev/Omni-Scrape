"""CLI support for LLM extraction. The Click commands live in ``main.py``; this module holds the logic.

stdout rule: a command either prints one JSON document to stdout (or writes ``-o``) or prints nothing there.
Messages, tables and error text go to stderr. Providers are built *before* any output so a slow or noisy SDK
import cannot interleave with results, and every provider this module creates is closed on the loop it used.

Exit codes: 0 ok, 1 other error, 2 usage/config, 3 budget, 4 refusal, 5 bad model output or schema generation
failed, 6 provider/API error, 7 SDK not installed, 130 interrupted.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Optional

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

console = Console(stderr=True)

EXIT_USAGE, EXIT_BUDGET, EXIT_REFUSAL, EXIT_OUTPUT, EXIT_PROVIDER, EXIT_NOT_INSTALLED = 2, 3, 4, 5, 6, 7


def _tokens_spent(exc: Exception) -> Optional[int]:
    details = getattr(exc, "details", None) or {}
    usage = details.get("usage")
    if isinstance(usage, dict):
        return sum(int(usage.get(k, 0) or 0) for k in
                   ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"))
    used = details.get("tokens_used")
    return int(used) if isinstance(used, int) else None


def _exit_code(exc: Exception) -> Optional[int]:
    from omniscrape.exceptions import (
        ConfigError,
        LLMBudgetError,
        LLMNotInstalledError,
        LLMOutputError,
        LLMProviderError,
        LLMRefusalError,
    )

    for cls, code in (
        (LLMNotInstalledError, EXIT_NOT_INSTALLED), (LLMBudgetError, EXIT_BUDGET), (LLMRefusalError, EXIT_REFUSAL),
        (LLMOutputError, EXIT_OUTPUT), (LLMProviderError, EXIT_PROVIDER), (ConfigError, EXIT_USAGE),
    ):
        if isinstance(exc, cls):
            return code
    return None


def report_error(exc: Exception) -> click.exceptions.Exit:
    """Print a one-line error (with tokens already spent, if known) to stderr and return the Exit to raise."""
    code = _exit_code(exc) or 1
    spent = _tokens_spent(exc)
    extra = f" (tokens spent: {spent})" if spent else ""
    console.print(f"[bold red]error:[/bold red] {escape(f'{type(exc).__name__}: {exc}{extra}')}", highlight=False)
    return click.exceptions.Exit(code)


def run_llm(coro: Any) -> Any:
    """``asyncio.run`` with LLM errors mapped to exit codes (stdout stays empty on failure)."""
    try:
        return asyncio.run(coro)
    except KeyboardInterrupt:
        raise click.exceptions.Exit(130)
    except click.exceptions.Exit:
        raise
    except Exception as exc:
        raise report_error(exc)


def load_json_file(path: str) -> Any:
    """Parse a JSON file; raises ``json.JSONDecodeError`` (callers decide whether that is a usage error)."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def is_generated_schema(data: Any) -> bool:
    return isinstance(data, dict) and "format_version" in data and "selectors" in data


def load_model(path: str) -> Any:
    from omniscrape.exceptions import ConfigError
    from omniscrape.llm.jsonschema import json_schema_to_model

    try:
        data = load_json_file(path)
    except json.JSONDecodeError as exc:
        raise click.UsageError(f"{path} is not valid JSON: {exc}") from exc
    try:
        return json_schema_to_model(data)
    except ConfigError as exc:
        raise click.UsageError(f"{path}: {exc}") from exc


def build_budget(max_cost: Optional[float], max_total_tokens: Optional[int]) -> Any:
    from omniscrape.exceptions import ConfigError
    from omniscrape.llm.budget import LLMBudget

    if max_cost is None and max_total_tokens is None:
        return None
    try:
        return LLMBudget(max_tokens=max_total_tokens, max_cost_usd=max_cost)
    except ConfigError as exc:
        raise click.UsageError(str(exc)) from exc


def resolve_cache(cache: bool, cache_path: Optional[str]) -> Any:
    if cache_path:
        return cache_path
    return True if cache else None


def require_llm_spec(spec: Optional[str]) -> str:
    from omniscrape.llm.factory import ENV_MODEL

    found = spec or os.environ.get(ENV_MODEL)
    if not found:
        raise click.UsageError(f"--llm MODEL is required (for example claude or litellm:openai/gpt-4o-mini); "
                               f"or set {ENV_MODEL}")
    return found


def make_provider_or_exit(spec: Optional[str], max_output_tokens: Optional[int]) -> Any:
    from omniscrape.exceptions import ConfigError
    from omniscrape.llm import factory

    try:
        return factory.make_provider(spec, max_tokens=max_output_tokens)
    except ConfigError as exc:
        raise click.UsageError(str(exc)) from exc
    except Exception as exc:       # LLMNotInstalledError and friends: exit code 7 with the install hint
        raise report_error(exc)


async def _close(provider: Any) -> None:
    closer = getattr(provider, "aclose", None)
    if closer is not None:
        await closer()


def extract_llm_json(
    fetched: Any, model: Any, *, provider: Any, mode: str, instructions: Optional[str], max_input_tokens: int,
    budget: Any, cache: Any,
) -> str:
    from omniscrape.llm.pipeline import extract_llm

    async def go() -> str:
        try:
            result = await extract_llm(
                fetched, model, provider=provider, mode=mode, instructions=instructions,  # type: ignore[arg-type]
                max_input_tokens=max_input_tokens, budget=budget, cache=cache,
            )
        finally:
            await _close(provider)
        for w in result.warnings:
            console.print(f"[yellow]warning:[/yellow] {escape(w)}", highlight=False)
        u = result.usage
        console.print(f"[dim]{u.requests} request(s), {u.total_tokens} tokens"
                      f"{f', ${u.cost_usd:.4f}' if u.cost_usd is not None else ''}"
                      f"{', cached' if result.cached else ''}[/dim]", highlight=False)
        return json.dumps(result.model_dump(mode="json", by_alias=True), indent=2, ensure_ascii=False, default=str)

    return str(run_llm(go()))


def estimate_json(fetched: Any, model: Any, *, spec: Optional[str], max_output_tokens: Optional[int], mode: str,
                  instructions: Optional[str], max_input_tokens: int) -> str:
    from omniscrape.llm.factory import ENV_MODEL
    from omniscrape.llm.pipeline import estimate_llm

    provider = None
    if spec or os.environ.get(ENV_MODEL):
        try:
            provider = make_provider_or_exit(spec, max_output_tokens)
        except click.exceptions.Exit as exc:
            if exc.exit_code != EXIT_NOT_INSTALLED:
                raise

    async def go() -> dict[str, Any]:
        try:
            return await estimate_llm(fetched, model, provider=provider, mode=mode,  # type: ignore[arg-type]
                                      instructions=instructions, max_input_tokens=max_input_tokens)
        finally:
            await _close(provider)

    est = run_llm(go())
    est["dry_run"] = True
    return json.dumps(est, indent=2, ensure_ascii=False, default=str)


def coverage_table(gen: Any) -> Table:
    table = Table(title=f"Generated schema for {gen.schema_name}")
    for col in ("Field", "Coverage", "Pages OK", "Problems"):
        table.add_column(col)
    for r in gen.report:
        table.add_row(escape(r.field), f"{r.coverage:.0%}", f"{r.pages_ok}/{r.pages}",
                      escape("; ".join(r.problems)) or "-")
    return table


def generate_json(
    pages: list[Any], model: Any, *, provider: Any, instructions: Optional[str], max_input_tokens: int,
    min_coverage: float, max_repairs: int, budget: Any, cache: Any,
) -> str:
    from omniscrape.exceptions import SchemaGenerationError
    from omniscrape.llm.schema_gen import generate_schema

    async def go() -> str:
        try:
            gen = await generate_schema(
                pages, model, provider=provider, instructions=instructions, max_input_tokens=max_input_tokens,
                min_coverage=min_coverage, max_repairs=max_repairs, budget=budget, cache=cache,
            )
        except SchemaGenerationError as exc:
            report = exc.details.get("report") or []
            table = Table(title="Schema generation failed")
            for col in ("Field", "Page", "Problem"):
                table.add_column(col)
            for h in report[:20]:
                table.add_row(escape(str(h.get("field"))), str(h.get("page") or "-"), escape(str(h.get("problem"))))
            console.print(table)
            raise
        finally:
            await _close(provider)
        console.print(coverage_table(gen))
        for w in gen.warnings:
            console.print(f"[yellow]warning:[/yellow] {escape(w)}", highlight=False)
        console.print(f"[dim]{gen.usage.requests} request(s), {gen.usage.total_tokens} tokens"
                      f"{f', ${gen.usage.cost_usd:.4f}' if gen.usage.cost_usd is not None else ''}[/dim]", highlight=False)
        return gen.model_dump_json(indent=2)

    return str(run_llm(go()))


def dry_run_generate(fetched: list[Any], model: Any, max_input_tokens: int) -> str:
    from omniscrape.client import build_scrape_result
    from omniscrape.llm.dom import build_dom_prompt
    from omniscrape.llm.schema_gen import field_specs, fields_block

    pages = [build_scrape_result(f) for f in fetched]
    prompt = build_dom_prompt(pages, fields_block(field_specs(model)), max_input_tokens=max_input_tokens)
    return json.dumps({
        "dry_run": True, "pages": len(pages), "est_input_tokens": prompt.est_tokens,
        "dom_truncated": prompt.truncated, "note": "estimate at ~3 characters per token; one repair round may "
        "double the cost",
    }, indent=2)
